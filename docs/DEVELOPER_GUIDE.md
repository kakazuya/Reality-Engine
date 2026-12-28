# Developer guide

Moved from `AGENTS.md` on 1 Nov 2026 so agents do not load it at every start; checked against the code on 2 Nov (T-045). Look up code with grep/read, or `code-tools` `outline` for one file's symbols, first.

> **Model pick: `tasks/RULINGS.md` (Models and keys); lane order: `reality_engine/scripts/harness_quota.py`. Sections below naming older models are historical records or the ladder in skill `model-ladder` — never copy a current pick from them. Retired wording: `docs/rulings/RETIRED.md` (enforced by `doc_gate`); weekly stale proposals: `python -m reality_engine.scripts.stale_sweep`.**

## 0. Code-vs-doc facts checked at `c0a34a66` (T-263, 7 Dec 2026)

Four statements in older docs did not match the code. The code says:

1. **FTS5 table.** Document-chunk full text is the FTS5 virtual table `intelligence_fts` (`reality_engine/db/schema.sql`,
   `-- 15. Full-text searchable document chunks`), written and queried by `reality_engine/db/repository.py`. It is a
   separate table keyed by `chunk_id`; `document_chunks` itself is a plain table. Other stores have their own FTS5
   tables (`doc_page_fts` in pilot3/v2 stores, `deck_chunks_fts`, `results_notes_fts`, `deck_page_text_fts`).
2. **Live search.** `plugins/reality-data/server/search_docs.py` fuses, by reciprocal rank fusion, the FTS5 leg
   (`intelligence_fts`), `local_dense` (the bge-small 384-d `vector_index` folder, `REALITY_VECTOR_INDEX` overrides it;
   the query is embedded locally by `reality_engine/ingestion/onnx_embedder.py`) and `seed_dense` (the stored 4,096-d
   Nemotron / Qwen vectors of the best FTS hits averaged into the query vector, no provider call). `paid_dense`, a live
   4,096-d query embed, runs only with `REALITY_DATA_ALLOW_PAID_EMBED=1` and only when `seed_dense` found nothing. No
   live 4,096-d query embedding happens by default. `reality_engine/search/hybrid_search.py` is legacy.
3. **Who runs OCR.** `reality_engine/processing/ocr_engine.py` `FinancialOCREngine` is instantiated by
   `reality_engine/ingestion/content_classifier.py` (scanned-PDF fallback, under 300 text characters). `reality_engine/v2/observations.py`
   never calls it: it reads OCR text already stored in `ocr_page` / `page_ocr` (written by `pilot3.ocr`, the HP
   TextRecognizer or the model OCR fills, section T-238 below).
4. **Forward panel path.** `reality_engine/research/strategy_runner.py` (T-258) reads
   `D:/RealityEngine/t260_v3/forward_panel.parquet` and `t260_v3/bse_reg30_vetoes.parquet` by default, while
   `reality_engine/research/forward_backtest.py` `DEFAULT_PANEL_PATH` / `DEFAULT_OUT_DIR` still point at the older
   `D:/RealityEngine/t260/` (both panels exist on `D:`). Run `forward_backtest` by hand with
   `--panel D:/RealityEngine/t260_v3/forward_panel.parquet` to match the ledger. Method docs:
   `docs/research/T-258_strategy_runner.md`, `docs/research/T-260_forward_backtest.md`.

**Code maps (snapshots, main checkout only).** `.ua/knowledge-graph.json` (Understand, analysed at `c0a34a66`: 251
files, 3,024 nodes, 5,686 edges, 9 layers: Data Ingestion; Document Processing & OCR; V2 Observations & Page Reading;
Storage & Schemas; Analytical Substrate Engines; Research & Factor Backtesting; Query, Search & Answer Synthesis;
Pipeline Orchestration & Interfaces; Project Config & Documentation; 14-step tour). Most-imported modules:
`reality_engine/config.py`, `reality_engine/db/readonly.py`, `reality_engine/db/repository.py`, `reality_engine/db/database.py`. Archify map:
`D:\RealityEngine\reports\2026-12-06_reality_engine_architecture.html`. Neither is in git; re-run after large moves.

## 1. System Architecture & Directory Map

Sections 1 and 2A to 2H describe the older research engine, which is still in the repo. The pilot lives in `reality_engine/pilot/`, `reality_engine/query/` and `tasks/pilot60/`: sections 2I to 2K.

```
repo root/
├── reality_engine/
│   ├── db/                 # SQLite (WAL) live databases + FTS5 table intelligence_fts, repository (no PostgreSQL is installed or used)
│   │   ├── schema.sql      # SQLite DDL (live): business_model_profiles, moat_evaluations, geographic_exposure, regulatory_political_risks, raw_documents, document_chunks, macro_events, ripple_effects (self-ref DAG)
│   │   ├── postgres_schema.sql # UNUSED: Postgres DDL kept for reference only; nothing runs on it (countries, industries, companies, business_model_profiles, moat_evaluations, raw_documents, document_chunks ivfflat, macro_events, ripple_effects PN/MN/S, financial_metrics, model_explainer_rankings, lens_activation_log, pruning_decay_config)
│   │   └── repository.py   # Query API & atomic persistence (moat_score GENERATED, ENI, ripple CTE, model rankings, dense substrate promotion)
│   ├── ingestion/          # Multimodal feeds with yt-dlp+Whisper & layout PDF parsing
│   │   ├── master_sync.py  # NSE & BSE scrip list synchronizer (ISIN anchor)
│   │   ├── nse_client.py   # NSE Full Bhavcopy, deliverable volume, PIT insider trades
│   │   ├── bse_client.py   # BSE Bhavcopy, corporate filings, announcements
│   │   ├── fundamentals_client.py # Quarterly/annual financials, balance sheet and solvency metrics (yfinance + BSE/NSE filings)
│   │   ├── financially_free_client.py # Advance/decline & market breadth, with fallback to local NSE index breadth
│   │   ├── headless_fetcher.py # Headless browser takes cookies/JWT for blocked BSE/NSE endpoints, replays them over HTTP; fails closed without Playwright
│   │   ├── macro_pdf_fetcher.py # Budget, PIB and RBI PDFs (cli: fetch-macro, alias fetch-headless)
│   │   ├── telegram_client.py # Thread listener with mock/offline fallback mode
│   │   ├── youtube_transcriber.py # yt-dlp + Whisper (local) + RapidOCR diarization (budget/RBI/Concall MP4), no cloud
│   │   └── pdf_ingestor.py      # Layout-aware PyMuPDF/Marker for Budget/Economic Survey
│   ├── processing/         # Analytics, distillation, ensemble, self-correction & causal reasoning
│   │   ├── technical_engine.py    # Rolling SMAs, RSI(14), delivery spike ratios (cutoff excludes plain noise)
│   │   ├── fundamental_engine.py  # YoY/QoQ revenue & PAT acceleration scores → financial_metrics
│   │   ├── financial_validator.py # Financial figure sanity/validation before dense-substrate promotion
│   │   ├── business_profiler.py   # Builds business_model_profiles archetype/recurrence/pricing_power
│   │   ├── composite_screener.py  # All-peers weighted ensemble ranker (FF5 + quality/policy/supply lenses), NOT top-down-only
│   │   ├── moat_scorer.py         # Moat=0.25*SC+0.25*NE+0.20*CA+0.20*IA+0.10*ES, width/trajectory
│   │   ├── policy_engine.py       # ENI=Severity(±5)×Prob, regulatory_political_risks aggregator
│   │   ├── distillation_engine.py # EAV + JSON business cyclicality & supply chain parameters → DENSE SUBSTRATE
│   │   ├── distillation_pruner.py # Raw→dense promotion + decayed-signal pruning helper
│   │   ├── vision_engine.py       # Multimodal vision-language extraction (slides/charts/tours) → visual_evidence_artifacts
│   │   ├── causal_engine.py       # Recursive CTE ripple_chain: PN=∏Pi, MN=RawN×PN×β, S=|MN|×20/(1+ln(1+Lag))
│   │   ├── macro_simulator.py     # Macro policy shock propagation & impact matrix
│   │   ├── pruning_engine.py      # Raw→dense promotion, decay λ; OWNS prune_decayed_signals(); structural-milestone (is_structural_milestone=1, T½ INF) survival
│   │   ├── ocr_engine.py          # RapidOCR on DirectML or CUDA, else CPU: image & document text extractor (DirectML detector input 2000 px, REALITY_OCR_MAX_SIDE; 1024 lost 10-13 pts recall, bake-off 18 Nov); FinancialOCREngine, called by ingestion/content_classifier.py
│   │   ├── document_parser.py     # PDF & presentation parser with section chunking → document_chunks (SQLite) + FTS5 intelligence_fts
│   │   ├── event_graph.py         # Transient event-graph spawner: parse %/date/exceptions, 2nd-order fwd/back supply chain
│   │   ├── ensemble_ranker.py     # Per-stock/sector/geo/time+conditions + investor-majority model_explainer_rankings
│   │   ├── eod_corrector.py       # Continuous self-correction: EOD price+FII/DII+event batch, per-scrip learned noise floor
│   │   ├── substrate_hygiene.py   # Trust layer: quarantines test/demo/synthetic-ISIN rows, reports structural degradation (constant features, template-less policy coverage); owns substrate_quarantine
│   │   └── peer_graph.py          # Analog peer graph: precomputed nearest neighbours over quantified substrate with feature-signal gating, per-pair coverage, drivers and anchor baselines; owns company_peer_graph/company_peer_features/company_peer_runs
│   ├── pipeline/           # End-to-end operational pipelines
│   │   ├── phase1_runner.py       # Ingestion, distillation to dense substrate, and checkpoint audit runner
│   │   ├── backfill.py            # Historical Bhavcopy session backfiller
│   │   ├── panic_monitor.py       # Market drawdown & crisis bargain absorption scanner
│   │   └── inbox_runner.py        # Local inbox PDF/image scanning & indexing → raw_documents
│   ├── search/             # Hybrid lexical & vector retrieval
│   │   └── hybrid_search.py       # legacy search (LanceDB/bge + FTS5); the live search is plugins/reality-data/server/search_docs.py (section 0)
│   ├── agent/              # High-context AI agent orchestration & deterministic tools
│   │   ├── schemas.py             # Generalized Pydantic lens contracts (MacroEventExtraction, AdjacentPossibleExtraction, VideoIntelligenceExtraction, any lens)
│   │   ├── tools.py               # Deterministic quantitative & causal tools (moat, ENI, ripple CTE, ensemble rank, event-graph)
│   │   └── orchestrator.py        # Multi-lens thesis synthesizer (dense substrate → peer ensemble → transient graph → MoE ranking → correction loop)
│   ├── reporting/          # Multi-format output exporters
│   │   └── writer.py              # JSON, Markdown, and HTML report generator
│   ├── ui/                 # Interactive financial terminal
│   │   └── dashboard.py           # Streamlit 6-tab analytical web application
│   ├── pilot/              # Pilot extraction: extract60.py, proto3.py (section 2I)
│   ├── query/              # Query layer, v4 in query/v4/ (section 2J)
│   ├── scripts/            # Fetchers, loaders, gates and reports, run with python -m reality_engine.scripts.<name>
│   ├── harness/, toolbelt/, tools/ # Test harness, shared helpers, tools/textrec (HP OCR helper)
│   ├── tests/              # Test suite
│   ├── cli.py              # Unified CLI entry point
│   ├── contracts.py        # Typed write contracts for the pilot measures
│   ├── raw_store.py        # Content-addressed raw files; RawStore fetches Drive-only files (T-102)
│   └── config.py           # Paths, PRAGMAs, API headers, and thresholds
├── plugins/                # MCP servers in .mcp.json: reality-data and code-tools (paths machine-independent since 5 Dec 2026: `python` on PATH, script path `${CLAUDE_PROJECT_DIR:-.}/plugins/...`, data root from the machine's REALITY_DATA_ROOT else the checkout). Agent workers start through T3 Code `delegate_task` (skill model-ladder); agy-worker, gemini-worker, gemini-web and the dsh/agy worker panes were deleted 5 Dec. plugins/dsh-worker stays on disk, unregistered, only because the feed registry (jobs.yaml + supervisor, used by data-gather), hp_worker and gap_loop tiers still import it
├── machines/               # How to operate each computer
├── tasks/                  # State, rulings, tickets, plans, reports
├── .kilo/
│   ├── command/            # Project slash commands (/test, /bootstrap, /dashboard, etc.)
│   ├── agent/              # Specialized agents (quant-analyst, macro-graph, pipeline-tester)
│   ├── setup-script.ps1    # Agent Manager worktree setup (PowerShell)
│   ├── setup-script.sh     # Agent Manager worktree setup (POSIX)
│   ├── run-script.ps1      # Agent Manager run/dashboard trigger (PowerShell)
│   ├── run-script.sh       # Agent Manager run/dashboard trigger (POSIX)
│   └── kilo.jsonc          # Project configuration & schema
```

## 2. Core Workflows & Operational Commands

### A. Testing & Verification
The full suite reaches 7.5 GB (T-006), so run it on the HP, not the MSI; on the MSI run the module you changed.
```bash
# Run all unit tests
python -m unittest discover -s reality_engine/tests -p "test_*.py"

# Run a specific test module
python -m unittest reality_engine.tests.test_phase1
python -m unittest reality_engine.tests.test_quant_hardening
python -m unittest reality_engine.tests.test_agent_and_reporting
python -m unittest reality_engine.tests.test_cli_and_dashboard
python -m unittest reality_engine.tests.test_derived_substrate
python -m unittest reality_engine.tests.test_peer_graph_and_hygiene
```

**Importing never touches a store.** The shared `db_manager` in `reality_engine/db/database.py` is `DatabaseManager(deferred=True)`: schema and migrations run once, at its first `get_connection()`/`session()`, not at import. Before 23 Dec 2026 any import of `reality_engine.ingestion` wrote to the live main store. `DatabaseManager(path)` without `deferred` still prepares its file at once. Guard: `reality_engine/tests/test_database_deferred.py`.

#### Test isolation (T-329)
The live stores under `reality_engine/data/*.db` and `D:\RealityEngine` are the one master copy, so a test run
never writes them. `reality_engine/tests/conftest.py` enforces this for pytest:
- On import it points `REALITY_DATA_ROOT` and `REALITY_ENGINE_DATA_DIR` at a throwaway directory (a fresh
  `tmp_path_factory` dir when the session fixture runs, else a `tempfile.mkdtemp` dir), before any test module
  imports `reality_engine.config` and binds `DATA_DIR`/`DB_PATH`. An existing value is kept only when it is
  already outside every live root; a live value is replaced and one warning is printed.
- A session-scoped autouse fixture (`_t255_isolated_store_root`) wraps `sqlite3.connect` for the whole session.
  A write connection (`rwc`/`rw`, plain path) into any live root raises `RuntimeError: T-255: refusing to open
  live store ...`. Read-only `file:...?mode=ro` (or `immutable=1`) URIs, `:memory:` and `mode=memory` stay allowed.
  "Live root" is path-based: this checkout's and the main checkout's `reality_engine/data`, plus
  `D:\RealityEngine`, `C:\RealityEngine` and `C:\RealityEngine_D`. A scratch checkout that only looks similar
  (the dsh-worker tests build `.../test-tmp/.../reality_engine/data`) is a fixture and stays writable.
- `reality_engine/tests/test_conftest_db_guard.py` covers the guard: blocks a fake live-path write, blocks a
  write URI, allows a temp-path write, a read-only URI and in-memory connections, and checks the session
  redirect. To silence the warning, export `REALITY_DATA_ROOT` to an empty directory before running pytest.

### B. Bootstrap & Data Ingestion
Initialize the database, ontologies, and historical market data:
```bash
# 1. Seed dynamic parameter ontologies and canonical causal graph nodes
python reality_engine/cli.py seed-ontologies

# 2. Synchronize master company directory across NSE and BSE
python reality_engine/cli.py sync-master

# 3. Backfill 25 historical Bhavcopy sessions
python reality_engine/cli.py backfill --days 25

# 4. Run full Phase 1 pipeline (Ingestion + Distillation to dense substrate + Top 200 checkpoint)
python reality_engine/cli.py run-phase1 --days 25 --top 200 --workers 8

# 5. Audit Top 200 data completeness checkpoint (DELIVERED facts + dense substrate)
python reality_engine/cli.py verify-checkpoint
```

**Results XBRL refresh (T-212, 14 Nov 2026).** `python -m reality_engine.scripts.fetch_nse_api_raw --datasets
nse_integrated,nse_integrated_xbrl` re-reads NSE's integrated-filing index (every page) and downloads each listed XBRL
not already held, then `python -m reality_engine.scripts.parse_nse_results_xbrl` parses only files not in `filings`.
Since raw files move to Drive after parsing (7 Nov), `fetch_integrated_xbrl` counts a file as held when it is in the
local `raw_market/nse_results_xbrl/` folder OR already a `filings.file` row of `reality_engine/data/results_xbrl.db`;
before this, an emptied local folder made every run re-download the whole archive. On 14 Nov the index had last been
read ~2 Nov, so `results_xbrl.db` held 2026-09-30 results for 307 symbols against ~2,400 for 2026-06-30 (PVRINOX's
28 Oct Q2FY27 filings among the missing); the refresh listed 4,205 new files Run 14 Nov 03:10-04:00 IST: 4,205 downloaded, 0 errors; parsed 4,199 ok + 6 no_facts (47 files/s); 2026-09-30 now 4,705 filings / 2,597 symbols. Post-deadline re-run 15 Nov: 539 more files fetched and parsed (0 errors, 335 no_facts in all), 2026-09-30 now 5,242 filings / 2,904 symbols; raw `nse_results_xbrl` (4,744 files) and the two `nse_integrated_*` index folders uploaded to `gdrive:InfoDiffusion_archive/msi_raw/<folder>` and deleted locally after an md5 re-check. The delete step acted on every `on_drive` manifest row until T-215 (15 Nov) scoped it to the call's `--root` folders; the 603 GB dry-run figure was 122,833 rows whose paths are `drive:arch17/...` Drive-side names, not local files. PVRINOX Q2FY27 XBRL: revenue from operations 20,620 mn standalone, 21,051 mn consolidated (other income 287 / 342), matching the printed pages T-208 reads. Raw files stay local until the post-deadline re-run, then one `raw_to_drive` sweep.

### C. Visual Dashboard Workflow
Launch the interactive Streamlit dashboard:
```bash
python reality_engine/cli.py dashboard --port 8501 --host localhost
# Web interface available at http://localhost:8501
```

### D. All-Peers Ensemble Screening & Alpha Generation
```bash
# Screen top 20 candidates via ALL-PEERS weighted ensemble (FF5 + quality/policy/supply lenses)
python reality_engine/cli.py screen --universe nifty200 --top 20 --ensemble

# Scan for panic/crisis bargain candidates (drawdown absorption)
python reality_engine/cli.py screen --crisis
python reality_engine/cli.py monitor-panic

# Synthesize daily high-conviction multi-lens thesis and export JSON/MD/HTML reports
python reality_engine/cli.py run-daily-alpha --universe nifty200 --top 20 --top-theses 5 --ensemble

# Inspect full intelligence dossier for a single stock (dense substrate + rankings)
python reality_engine/cli.py inspect-stock HAL
```

### E. Transient Event-Graph & Causal Reasoning
```bash
# Trace downstream transmission walk from a macro/policy node
python reality_engine/cli.py trace-causal-chain --node UNION_BUDGET_2026_RAIL_CAPEX --max-hops 3

# Simulate shock propagation across sectors and companies
python reality_engine/cli.py simulate-macro-shock --shock COMMODITY_CRUDE_OIL --sector ALL

# Spawn a transient event-graph (e.g. US tariff removal): parse %/date/exceptions, 2nd-order fwd/back supply chain
python reality_engine/cli.py spawn-event-graph --event US_TARIFF_TEXTILE_RELIEF --max-hops 3

# Inspect per-stock/sector/geo + investor-majority model rankings
python reality_engine/cli.py rank-models --symbol HAL --investor-majority FII
```

### F. Continuous Self-Correction (EOD + Event)
```bash
# EOD correction batch: EOD price + FII/DII + major event → re-rank lenses, mutate embeddings, update substrate
python reality_engine/cli.py correct-eod --universe nifty200

# Event-driven correction (material news only, NOT intraday noise)
python reality_engine/cli.py correct-event --event US_TARIFF_TEXTILE_RELIEF

# Show learned per-scrip noise floors
python reality_engine/cli.py noise-floor --symbol TITAGARH
```

### G. Inbox Ingestion & Concall Search
```bash
# Process research reports and charts from reality_engine/data/inbox/
python reality_engine/cli.py process-inbox

# Macro feeds: central and state budgets, PIB, RBI (fetch-headless is an alias of fetch-macro)
python reality_engine/cli.py fetch-macro --source pib

# Search concall transcripts and investor presentations (hybrid lexical + vector)
python reality_engine/cli.py search-concall --query "order book capex margin guidance" --symbol TITAGARH
```

### H. Substrate Trust & Analog Peers
```bash
# Materialize the quarantine key set and print the degradation report
# (test fixtures, demo seeds, synthetic-ISIN companies; constant features, etc.)
python -m reality_engine.scripts.run_substrate_hygiene

# Precompute analog nearest neighbours over the dense substrate (structural families)
python -m reality_engine.scripts.run_peer_graph --top-k 20
python -m reality_engine.scripts.run_peer_graph --dry-run    # gate report only, no writes
```
Both scripts print an `ALL CHECKS PASSED` block and are idempotent. Read peers back with
`peer_graph.neighbours(conn, "TITAGARH")` — every row carries similarity, coverage, shared
families, the anchor's baseline (so `lift` is interpretable) and the features that drove the match.

### I. Pilot extraction: write contracts, whole-page recall (T-016), page OCR (T-034) and the number check (T-040)

The pilot-60 extraction stores 16 measure tables (`reality_engine.pilot.extract60.TABLES`).
Code: `reality_engine/contracts.py` (the contracts), `reality_engine/pilot/extract60.py` (selection,
prompts, the single write path), `reality_engine/pilot/proto3.py` (the dry run and the T-040
re-read), `reality_engine/tests/test_contracts.py` (acceptance checks).
Each measure now has a typed contract in `reality_engine/contracts.py`: allowed unit, numeric
range, and the words its own quote must print within 60 characters of the number. The number
must be in the quote; a digit that only appears inside a label (`Q4` read as 4.0) is rejected.
Evidence is typed: a document page (`page >= 1`), an XBRL filing (`source == "results_xbrl"`,
whose quote prints rupees and is compared at /1e7), or a BSE announcement headline
(`source_doc_id` starts with `bse_ann:`; announcement tables may carry a headline instead of a
page). Every row still needs `known_at` and its period.

`extract60._write` is the only INSERT path for the measure tables (Arm A code rows, the
announcement regex pass, the BSE rating feed, the model reader and `repair` all go through it):
it runs `contracts.check` first, and a rejected row goes to `extract_reject` with the reason
`contract:<measure>:<code>` (counted per measure) — never dropped silently. `proto3.py` has no
direct measure-table INSERT.

Recall: a number-dense chunk is sent to the reader whole instead of through the passage picker.
Measured on the 3-company store (2026-11-02): 4,265 chunks, density p50 9.2, p75 22.4, p90 39.2
numbers per 100 words; the rule is `>= DENSE_MIN_NUMBERS (20)` numbers and
`>= DENSE_PER_100_WORDS (30.0)` per 100 words, which marks 622 chunks. A whole page is never cut;
a prompt splits only at `READER_INPUT_LIMIT_TOKENS (100,000)`. A dry run with no model calls
prices it at 3,356,735 input tokens / $0.5035 for the three companies (dense pages alone:
3,053,429 tokens / $0.458); the previous passage-picker Arm B run used 667,305 input tokens.

```bash
# New contract tests (16 passed)
python -m pytest reality_engine/tests/test_contracts.py -q
# Existing module tests (30 passed, 6 skipped: artifact/report tests need a built DB)
python -m pytest reality_engine/tests/test_extraction_pilot60.py -q
# Read-only dry run: stored rows vs contracts + whole-page token/cost estimate (no model call)
python -m reality_engine.pilot.proto3 dryrun
```

`dryrun` reads `extract_proto3.db` from the worktree when present, else from
`REALITY_DATA_ROOT`, and writes only `.tmp/proto3/dryrun.json`. Its 2026-11-02 read:
1,042 rows kept and 158 rejected (13.2%); the top tables are `capex_project` 1/4,
`company_price_revision` 2/6, `company_segment_pnl` 25/72 and `rating_action` 7/16, and no
table is over 90%. The biggest reject class is `measure_term_absent`: a chart-axis or table-cell
quote prints the number but not the word that says what it is.

`REALITY_EXTRACT_TIMEOUT` sets seconds per reader call in `reality_engine/pilot/extract60.py` (default 300). At the old 90 seconds, every max-effort call timed out (121 to 164 s measured on 2 Nov) and counted as an empty document, and one max-effort call spent all 32,000 output tokens and returned no text, so the reader runs at `~low`. Progress lines now show errors.

#### Page OCR overlay for thin deck pages (T-034)

Historical (T-034, PC era; the file is not on laptop main). The HP job wrote one row per page to `ocr_pages.jsonl.gz` in `tasks/pilot60/proto3_text/`
(`isin`, `symbol`, `doc_type`, `doc_date`, `file_name`, `sha256`, `page`, `text`,
`mean_confidence`, `low_conf_numbers`, plus `why`, `existing_chars` and `existing_text`
from `tasks/pilot60/proto3_text/thin_pages.py`). The file is optional at run time:
`extract60.load_store` joins its rows to `doc` by `sha256`, and a missing file changes
nothing. `REALITY_OCR_OVERLAY` overrides the path; an empty value disables the overlay.

- `why="thin"` means that PDF page has under 400 characters of text layer (measured on the
  three companies' 2,107 deck pages, 2026-11-02: every one of the 352 pages under 200
  characters sits inside a multi-page chunk, so thinness is a page property, not a chunk
  length). Such a row is applied as a one-page chunk `ocr:{doc_id}:{page}` with
  `section="ocr"`, `text_source="ocr"`, the real page and `doc_id`, and
  `low_conf_numbers` — unless its OCR text is blank or its row carries an `error` (T-040:
  a failed page is no reading, and the number check marks its rows `unchecked`).
  An existing chunk's body is never replaced or edited, single-page or multi-page.
- `why="layer_check"` never changes what extraction reads; the numbers in the row's
  `existing_text` and in its OCR text are compared in both directions and logged per
  document in `OCR_STATS["per_doc"][doc_id]["numbers_only_in_text"]` /
  `["numbers_only_in_ocr"]`. Reading `existing_text` from the row means the check works
  for pages inside multi-page chunks too. An errored row is not compared at all.
- A row without a valid `why` is counted in `OCR_STATS["pages"]["bad_rows"]` and not
  applied; a thin row whose `sha256` matches no document is counted in
  `["thin_unmatched"]`. `THIN_PAGE_CHARS` / `REALITY_OCR_THIN_CHARS` are gone —
  `thin_pages.py` decides thinness. `load_ocr_pages` keeps every row, including a blank
  text and an `error` row (they used to vanish, which made the number check report a
  missing page as if it had never been read); `apply_ocr_overlay` is what skips them.
- Every chunk carries `text_source` (`chunk` or `ocr`). The selector sends every whole
  page whole in page order, so an added OCR chunk reaches the reader even with empty
  `tags` and `section="ocr"`. T-040 rule: an OCR chunk is whole only when its text holds
  at least 2 distinct numbers (section dividers print 0 or 1 — 210 of the first 572 thin
  pages — and take the ordinary keyword path); a `chunks_v3` chunk stays whole on the
  number-density rule. `validate` sets `source = 'ocr'` when the matched passage is the
  OCR chunk, and keeps `chunks_v3` when the quote is found only in the original chunk
  (including a multi-page chunk covering the same page).
- `build` prints the overlay summary and stores `OCR_STATS` in `extract_run.notes`;
  `proto3 dryrun` reports the same figures in `ocr_overlay` per company and doc type —
  thin rows applied and unmatched, layer-check pages compared, numbers only in the text
  layer, numbers only in OCR, bad rows, and the input-token change — in
  `.tmp/proto3/dryrun.json` and on stdout.

```bash
# Page OCR overlay fixtures: thin page inside a two-page chunk, reader selection and
# page order, OCR and chunks_v3 quote sources, layer-check numbers both ways, a row
# without why, a missing file, a thin row unmatched to a document, and the T-040
# whole-page rule (1 distinct number is not whole, 2 are) (10 passed)
python -m pytest reality_engine/tests/test_ocr_overlay.py -q
```

#### Number check: confirmed, disputed or unchecked (T-040)

Owner's ruling (2 Nov): neither the PDF text layer nor the OCR reading is trusted alone,
so every written number carries the verdict of both. T-034 only compared numbers on
`layer_check` pages and logged the differences; T-040 compares each extracted number's
own printed token at write time and records it in a table. Known text-layer faults it
must catch: a Tata Elxsi page prints `0055.19` where the PDF shows `10,056.19` (the
digits are a broken glyph run, not a value), and another page's font encoding yields
`D00349` (not a number at all, so it is absent from both number sets).

- Table `number_check` in the extract DB (DDL in `extract60.py`; additive, none of the
  16 measure tables gains a column): `table_name`, `row_pk` (the measure row's primary
  key as text — all 16 tables are `WITHOUT ROWID`, so there is no rowid), `doc_id`,
  `page`, `printed_token`, `in_text_layer`, `in_ocr`, `quote_source`,
  `ocr_mean_confidence`, `in_low_conf`, `other_token`, `status`, `reason`,
  `resolved_value`, `resolved_by`.
- The token is the one the row's own value came from, found in the row's quote through
  the validator's matcher (`printed_tokens`, shared with `numbers_in`/`value_in`, so the
  same regex and the same 2% tolerance apply). It is compared, normalised with
  `_page_numbers` (`1,000` and `1000` are one reading), against that page's
  `existing_text` (text layer) and `text` (OCR). `confirmed` when both carry it;
  `disputed` when only one or neither does, including a blank OCR text with no error;
  `unchecked` with a `reason` of `no_value`, `no_page`, `no_ocr_row`, `ocr_error` or
  `no_printed_token`. `other_token` is the other source's reading of the same number —
  a similarity pick, not a binding: it can only become `resolved_value` if a re-read
  equals it exactly.
- `_write` is still the only path that stores a measure row: after `contracts.check`
  accepts it, the same call records the verdict. Rows already stored are not rewritten
  (`INSERT OR IGNORE` → `rowcount == 0`), so re-running `build` keeps a resolution.
  `repair` deletes and re-inserts the measured rows and therefore recomputes the
  verdicts: run `recheck` again afterwards. No measure row is ever edited by the check.
- `python -m reality_engine.pilot.proto3 recheck` re-reads each `disputed` row with the
  existing RapidOCR engine on the MSI CPU (no model call, no network, no GPU): it renders
  the PDF page from the doc's `raw_path`, locates `printed_token` with PyMuPDF
  `search_for`, crops it with a 12 pt margin at 600 DPI and OCRs the crop; a token it
  cannot locate falls back to the whole page at 400 DPI. The row resolves only when the
  re-read equals exactly one of the two candidates (then `resolved_value` and
  `resolved_by='rapidocr_crop'`); otherwise it stays `disputed`. It prints counts by
  status and by which source won (the quote's own reading or the other one) and writes
  `.tmp/proto3/recheck.json`. It edits only a copy under `.tmp` —
  `REALITY_RECHECK_DB`, or a `REALITY_EXTRACT_DB` that points under `.tmp`, else
  `.tmp/pilot60/extract_pilot60.db` — and refuses the live store.
- `proto3 dryrun` gains a `number_check` block: counts by status per company and doc
  type (joined to the doc by `doc_id`), totals, and the `unchecked` rows split by
  `reason`. `{"present": false}` when the DB predates the table.

```bash
# Number-check fixtures: both readings confirmed; 10,056.19 vs 0055.19 disputed from
# either quote source; 1,000 == 1000; no row and an errored row unchecked; blank OCR
# disputed; write path stores the verdict and leaves the measure row alone; the dry-run
# block's counts; recheck resolves on an exact candidate and stays disputed otherwise
# (15 passed, engine stubbed)
python -m pytest reality_engine/tests/test_number_check.py -q
# The four pilot acceptance files together (71 passed, 6 skipped: artifact tests need a built DB)
python -m pytest reality_engine/tests/test_number_check.py reality_engine/tests/test_ocr_overlay.py \
    reality_engine/tests/test_contracts.py reality_engine/tests/test_extraction_pilot60.py -q
# Disputed numbers re-read on an enlarged crop (free CPU OCR; needs the DB under .tmp)
python -m reality_engine.pilot.proto3 recheck
```

### J. Query layer v4: the extract-row load and passage answers (T-038)

`extract_proto3.db` was built before the contracts, so the v4 loader re-checks every row and
routes it with a declared measure map (`reality_engine/query/v4/load_fact.py`):

```bash
# load into a COPY of fact_v4_pilot.db (never the live store); prints loaded / existing /
# contract-failing / unmapped counts
python -m reality_engine.query.v4.load_fact --fact .tmp/proto3/v4/fact_v4_pilot.db
```

Its 2026-11-02 read of the three-company extract store: **218 rows loaded**, 3 already present,
**108 refused by `contracts.check`** (the store's two `nim_pct` rows are both above 25% and stay
out) and **844 rows over 375 measures with no mapping, listed and not loaded** — gross NPA is not
loaded as the net-NPA atom. A loaded row keeps `known_at` (the executor cuts `known_at <= as_of`
at read time) and its `doc_id`, `page` and `quote` in the additive `fact_provenance` table.

A narrative question whose decomposer part names no topic or page is answered with
`answer_type = passages`: local BM25 over that one company's chunk bodies, no embeddings, no
model, no paid call, each quote a contiguous substring of the chunk `body`. A passage never
counts as an answer (`case_answered` stays no) and a miss is a typed refusal. The chunk store is
`REALITY_CHUNKS_V3` (`run.Stores.chunks`); a blank `as_of` is `2026-10-19`.

```bash
# KEC's 10 concall PDFs into a chunks store (idempotent on sha256; the raw dir is read-only)
python tasks/pilot60/proto3_text/kec_load.py --db .tmp/proto3/chunks_v3_pilot.db
# the 153 three-company bank rows against stores under .tmp: no model call, no score
$env:REALITY_V4_PILOT=".tmp/proto3/v4"; $env:REALITY_CHUNKS_V3=".tmp/proto3/chunks_v3_pilot.db"
python tasks/pilot60/run_proto3_bank.py
```

The 2026-11-02 run: 153 rows — **35 answered, 11 `passages`, 107 refused**; the top refusal is
142 parts with no row in the store. It also prints how many distinct questions each passage
serves (26 passages: 23 serve one question, 3 serve two — maximum two, against the previous
prototype's two rows for eight questions). Check: `reality_engine/tests/test_proto3_wiring.py`
(10 tests).

A disputed number (T-040) is not loaded unless `proto3 recheck` settled on the number the row stored; the load prints how many it kept out.

### K. Worker review log: calls, tokens, time and Claude's review (T-043)

`reality_engine/scripts/worker_review.py` measures every dsh job and every Claude session
from records only — no model call, no network, and nothing written outside `--out`, so it
is safe to rerun:

```bash
# Workers, Claude, Reviews and Trends sheets; the workbook is generated, never committed
python -m reality_engine.scripts.worker_review build --out tasks/efficiency/WORKER_REVIEW_LOG.xlsx
# The last 5 reviews' prompt / permission / scope changes, for writing the next brief
python -m reality_engine.scripts.worker_review last --n 5
```

The **Workers** sheet takes one row per `plugins/dsh-worker/runtime/jobs/*/` from
`result.md.events.jsonl`, `progress.jsonl`, `status.json`, `job.json` and `brief.md`: tool
calls measured from the event stream (and before the first edit, shown beside the status
record's own count), the brief's `Budget:` total and before-first-edit budget with the
over-budget flags, the worker's own reported total and its gap against the measured count,
the tool mix, failed results and repeated reads, the last progress row's input / cache-read
/ output tokens and model steps, and the commit's changed files and added/removed lines.
When no record reports reasoning tokens, the estimate is `thinking_chars / 4` in
`thinking_tokens_est` (so the column name says estimate) and
`output_tokens_excl_thinking_est` splits it out. `job_type` is filled from a review row
only and stays blank otherwise.

The **Claude** sheet walks `~/.claude/projects/` and `~/.claude-neo/projects/` (the same
junction, read once) for this repo's project directories, reusing
`tool_usage_report.read_claude` so usage is counted once per message id; it adds the tool
mix, the account from a launcher title such as `neo-Info_Diffusion_Model`, and Claude's own
code edits. The **Reviews** sheet shows `tasks/efficiency/worker_reviews.jsonl` as written,
joined by id (a session review id `session-<uuid>` matches the transcript's bare uuid), and
says `review due` where a job or session has no review. **Trends** gives medians of calls,
calls before the first edit, output tokens, minutes, tokens per changed line and the share
over budget, by day and by job type.

First build (2026-11-02): 283 jobs, 37 Claude session transcripts, 6 reviews; job
`20261101T210210Z-521b20a9` measured 164 tool calls, 30 before its first edit (both sources
agree), budget 90 and 20, 99,063 output tokens and 101 model steps. Test file:
`reality_engine/tests/test_worker_review.py` (8 tests).

### L. Watching jobs at every prompt: running, stalled, failed, unreviewed (T-044, T-050, T-053)

`list_workers` returns **running jobs first, then the rest newest started**,
across hosts and with or without a workspace filter
(`plugins/dsh-worker/server/core.py`, `Manager.list_workers`; the MCP tool text
in `plugins/dsh-worker/server/plugin_server.py` states the same order). The old order was
the job-folder name, and because HP folders start with `hp-` they sorted ahead
of every local folder, so a live overnight job could sit past the limit while
25-Oct names filled the page.

`reality_engine/scripts/job_watch.py` prints only the jobs that need attention,
with no model call and no network call. A `UserPromptSubmit` hook in
`.claude/settings.json` runs it on every prompt, so its lines reach the session: `status` also prints one
`RUNNING agy <job_id> (<model>) Nm, S steps, T tool calls, tokens in / cached / out / thinking` line per live
agy (Hydrogen) job (`agy_lines`, 14 Nov), parsed from the job's `events.jsonl` with `parse_events` in
`reality_engine/answer/agy_call.py`; `wait` ignores agy jobs (register one with `add` and `--pid`). The agy-worker
plugin that wrote those job folders, its `agy-workers` pane, the `dsh-workers` pane and the repo's
`.claude-plugin/marketplace.json` were deleted on 5 Dec 2026 (workers now start through T3 Code), so the agy line
is normally empty; T3 shows its own delegated tasks.

```bash
python -m reality_engine.scripts.job_watch status   # at most 12 lines; silent when healthy
python -m reality_engine.scripts.job_watch add backfill .tmp/backfill.log --pid 1234
python -m reality_engine.scripts.job_watch add ocr .tmp/ocr.log --stall-seconds 900   # slow-commit log: its own quiet window
python -m reality_engine.scripts.job_watch wait     # background it: the harness wakes Claude when it exits
python -m reality_engine.scripts.job_watch ack <job_id_or_name> --note "checked the diff"
python -m reality_engine.scripts.job_watch ack --all-ended
```

`status` reads `plugins/dsh-worker/runtime/jobs/*/status.json`, each active job's `heartbeat.json`
and `result.md.events.jsonl`, `tasks/efficiency/worker_reviews.jsonl` and
`.tmp/job_watch_acks.jsonl`, and only job folders whose
`status.json` changed in the last 48 hours. Lines are `RUNNING <job> <minutes>m,
<tool calls> tool calls`, the count taken from the events file as `worker_status` counts it (T-096;
`progress.jsonl` is a 20-minute digest and only the fallback, for HP jobs and fixtures);
`WAITING <job> for a reply <minutes>m, <tool calls> tool calls, wait ends in <minutes>m` at once when
the worker's turn ended and a follow-up wait is open (`awaiting_input` with a valid
`awaiting_deadline`, the rule of `core._awaiting_input_valid`: a flag with a missing, lapsed or
implausible deadline falls through to the stall rule; a `heartbeat.json` caught mid-write falls back
to the `heartbeat_live` copy in `status.json`); `STALLED` when a running job has been idle more than
10 minutes, idle counted from the latest of `worker_activity_at`, the heartbeat's
`last_activity_at` and a write to `steering.jsonl`, so a reply restarts the window instead of
reading as a stall before the worker's first event (a status ping or a claim restarts it too);
`ACKED <job> waiting for a reply|stalled <minutes>m, <tool calls> tool calls` when that state has
been acked (below); `ENDED BADLY ...` for failed, lost, cancelled or
lease-expired jobs with no review row; and `FINISHED, NEEDS REVIEW <job> <branch>` when a job
finished in the last 48 hours, has no review row (`id`) and is not done yet: merged branches and
merge subjects count as done (three local `git` calls, skipped when nothing needs it), and so does
a branch that no longer exists (deleted after review; an empty branch list means `git` did not
answer and proves nothing). STALLED and WAITING, then RUNNING and ACKED, come first whatever their age; the rest sort
newest first, so the 12-line cap drops the oldest history and never a live job. A registered
non-worker process is `STALLED` when its log has not changed for its own quiet window: the
`--stall-seconds S` given to `add`, else `JOB_WATCH_REGISTERED_STALL_SECONDS`, else 5 minutes (an
OCR run commits every ~20 pages, so a slow one registers a longer window and stops raising false
stalls that block the Stop hook), and `ENDED` when its `--pid` is gone; a
registration without a pid keeps `wait` watching while its log is still changing, then stalls. Its
record is `.tmp/job_watch.json`. Exit code is 0 in every case and a corrupt record is skipped.

`wait [--timeout-seconds N] [--poll-seconds 20] [--ignore-existing]` first reports anything already
waiting for review: before it takes its baseline it returns the existing `STALLED`, `WAITING`, `ENDED`,
`ENDED BADLY` and `FINISHED, NEEDS REVIEW` lines, so a finish that landed while the session was
busy is never swallowed (`--ignore-existing` restores the old behaviour of hiding those lines in
the baseline). It then polls and exits 0 as soon as a line moves to STALLED, WAITING, ENDED or FINISHED
that was not in that state in the baseline (a state that passes leaves the baseline, so a second
stall or wait of the same job fires), or as soon as no job record is active and no live
registered process remains (the records are read again, not the 12 capped lines, and the poll
snapshot is uncapped, so a finish ranked past the cap cannot hide). An invalid or half-written
`status.json` counts as active, so a poll landing between two writes neither crashes `wait` nor
lets it exit with nothing to say. On the timeout (default 3300 s) it prints
`TIMEOUT still running: <lines>`, joined by ` | `. While it runs it keeps one file per waiter,
`.tmp/job_watch_wait/<pid>.json`, holding its pid, process creation time and start time, and
removes that file on every exit, Ctrl-C and exception included (try/finally); two waiters cannot
remove each other's record, and a hard-killed waiter's file reads dead because the pid is gone or
its creation time no longer matches (Windows: psutil when installed, else ctypes
`GetProcessTimes`; pid-only when the OS will not say). Run it as a background Bash command: Claude
is woken when the command exits, which is what makes a finished worker reach it without a prompt.

`ack <job_id_or_name> [--note TEXT]` appends `{"id", "acked_at", "note"}` to
`.tmp/job_watch_acks.jsonl` and removes a registered name from `.tmp/job_watch.json`. An ack covers
only a state that began before `acked_at` (T-096). An acked stall or reply wait reads `ACKED`, which
is outside the `wait` states, passes the Stop hook and asks for no armed waiter; once the worker acts
again, its next stall, wait, failure or finish is raised afresh, so acking a live worker cannot hide
how it ends. `worker_reviews.jsonl` rows have no date and hide a job's end state as before; they do
not touch a live job's line. `ack --all-ended` acks every `ENDED` and
`ENDED BADLY` line shown; `STALLED`, `WAITING` and `FINISHED, NEEDS REVIEW` are left for a real look.
The Stop hook (`reality_engine/scripts/session_hooks.py`) blocks one stop on `WAITING` as it does on `STALLED`.

Fixture and worktree overrides: `JOB_WATCH_REPO_ROOT` (defaults to this checkout),
`JOB_WATCH_ACKS`, `JOB_WATCH_STATE`, `JOB_WATCH_WAIT_DIR`, `JOB_WATCH_REGISTERED_STALL_SECONDS`
(default 300, the registered log-quiet window when the record has no `--stall-seconds`) and the
existing `DSH_WORKER_RUNTIME_DIR`.

First measured `status` run (2026-11-02, 284 job folders): 0.36 s wall (0.29 s in process), one
running job and eleven failed/needs-review lines. Tests: `python -m pytest
reality_engine/tests/test_job_watch.py -q` (51 tests) and the real-subprocess stress suite
`reality_engine/tests/test_job_watch_stress.py` (14 scenarios: a worker that starts waiting wakes `wait`
within two polls, an ack stops `wait` and the Stop hook until the worker waits again, finish before the baseline,
running to finished within two polls, corrupt status during a poll, 40 jobs, a finish past the
12-line cap, a registered job stalled without a pid and a registered pid that exits, a
hard-killed waiter plus pid reuse, two waiters, Stop-hook latency over 40 jobs (measured 0.4–2.0 s
across seven runs on the MSI; the suite fails above 3 s), timeout line).

### L3. Opus headless analysis sessions (T-160, 10 Nov 2026)

`python tasks/night_loop/opus_headless.py start <name> <brief.md> [--hours 3]` runs `claude -p` with Opus 5.5 (effort
high) on the Wolf account (`CLAUDE_CONFIG_DIR=C:\Users\user1\.claude-neo`), hidden and detached through
`Win32_Process.Create`, with only the reality-data MCP, no Edit/Agent/commit/merge/push tools and a 600k context stop.
It is for reading and judgement work DeepSeek cannot do alone (audits of held-but-not-queryable data, independent
grading of a worker's sample); it changes no code and writes only the files its brief names. Status, transcript, log
and the final answer go to `D:/RealityEngine/night_loop/opus/<name>/`; briefs live in
`D:/RealityEngine/night_loop/opus/briefs/`. `status <name>` prints the status file. Owner allowed spare Wolf usage
for this on 10 Nov.

### L2. One provider session per dsh worker (T-069)

Every dsh worker sends its own `x-opencode-session`, stable for that worker's whole run, follow-ups and restarts
included, and different from every other worker's. `reality_engine/scripts/go_session.py`
`worker_session_id(job_id, model, key)` puts the job id in the uuid5 `job` part; the plugin
(`plugins/dsh-worker/server/core.py`, `_provider_session`) reports that value in `job.json`/`status.json`, and the
harness (`reality_engine/scripts/run_deepseek_harness.py`, `build_patch` and the status metadata) sends the same
value as the header, so both are computed by one shared function. The plugin passes the job id as `--job-id`; a run
started by hand derives it from the resolved `--out-file` path, so repeating a command repeats its id and a different
out-file gets a different one. HP jobs (`reality_engine/scripts/hp_worker.py`) do not call `go_session` directly;
their out-file is `jobs\<job_id>\result.md`, so the harness fallback gives each HP job its own stable id.
`session_id(job, model, key, lane)` keeps its signature for every other caller. Go accounts: see L2a (T-253, 5 Dec: whichever Go key answers; `OPENCODE_GO_API_KEY_2` is tried first only when the process knows nothing yet). Tests, one file per process and no
model run: `python -m pytest reality_engine/tests/test_dsh_worker_plugin.py -q` and
`python -m pytest reality_engine/tests/test_deepseek_harness_controls.py -q`.

### L2a. OpenCode Go calls: whichever key answers, session header, User-Agent (T-234, T-253)

Owner, 5 Dec 2026 (T-253, replaces the 4 Dec "key 2 only" rule): the Go keys rotate monthly, so every OpenCode Go call
uses **whichever key answers now**. The two names are `OPENCODE_GO_API_KEY_2` and `OPENCODE_GO_API_KEY`; with nothing
known yet they are tried in that order. `reality_engine/llm_go.py` remembers, per process and for
`KEY_MEMORY_SECONDS` (30 min), the NAME of the key that last answered 2xx and of a key refused with 401/403 (never a
key value; nothing on disk; `reset_memory()` forgets). `go_key(env=None)` / `go_key_env(env=None)` give the key in
use (never printed), `resolve_key(key_env, env)` maps a Go key name (or none) to it and reads any other name as is,
`note_status(name, status)` records how a key fared, `other_key_env(name, env)` names the other set key with a
different value, and `go_post(url, json=..., session=..., timeout=..., env=None, post=None)` sends with the key in use
and on 401/403 retries ONCE with the other key (no retry on 429/5xx, nor when only one key is set or both names hold
the same value). Go also refuses a chat call without `x-opencode-session` (HTTP 400 MissingSessionID) and asks each
client to send its own User-Agent: `go_headers(session=None, key=None)` (Authorization, Content-Type,
`x-opencode-session`: the caller's stable `go_session.session_id`, else one `re-<uuid4 hex>` per process, and
`User-Agent: reality-engine/1.0`) and `is_go_url(url)` (`opencode.ai/zen/go`, `opencode.ai/inference/go`).

Callers on it: the shared model post in `reality_engine/v2/reference_pages.py` `_model_call` and
`reality_engine/v2/observations.py` `post_once` post Go URLs through `go_post` (the one retry; T-253); the rest build
their own request from `go_headers`/`go_key`/`resolve_key`, so they use the key that answered last in the process.
`answer/answer_step.py`, `answer/plan_model.py`, `pilot3/second_read.py` and `query/v4/map_vocab_beam.py` take their
key from `go_key(stored_env())` (environment plus registry), and in each attempt use `current_key(key)` and
`note_key(key, status)`, so a 401/403 moves them to the other key. These do not retry yet: `promote_vocab`, `driver_claims`, `extract60`, `ar_queue` (`go:` readers),
`concall_pilot`, `concall_deepseek` (`--keys`, default `OPENCODE_GO_API_KEY_2`, resolved to the key in use), `deepseek_heartbeat`,
`extract_deck_figures`, `extract_news_prices` (its residue pass sent no session header before), `ingest_annual_reports`
(`go_keys` in `reality_engine/scripts/reader_profiles.json` name `OPENCODE_GO_API_KEY_2`, which resolves to the key in use; one reader per distinct key),
`new_reader_check`, `policy_register` (`--key`, a Go name resolves to the key in use), and the one-off scripts `tasks/answer_bench/truth_judge.py`,
`tasks/arch_v4/analyst_test/beam.py`, `tasks/arch_v4/reader_test/beam_client.py`, `tasks/arch_v4/nid_beam_preread.py`,
`tasks/pilot60/pilot_bank/reads.py`. Not changed: `tasks/ar_study/free_test/free_reader_test.py` (old multi-gateway
study, uuid4 session per call) and `tasks/pilot60/gate_run.py` (message text only).

dsh (external binary, not patched): the harness `reality_engine/scripts/run_deepseek_harness.py` maps account `'2'` to
key 2 (default, `ACCOUNT`) and `'1'` to the fallback key, and its `--patch` provider route now carries
`x-opencode-session` (per worker, L2) and `User-Agent: reality-engine/1.0` in `headers`. `dsh_batch`, `hp_worker`
(`HP_WORKER_ACCOUNT` default `2`) and the plugin (`plugins/dsh-worker/server/core.py` `ACCOUNT`, `KEY_ENV`,
`KEY_ENV_BY_ACCOUNT`; `plugins/dsh-worker/server/plugin_server.py` text) follow; any other account is refused
(`account_invalid`). The staged profiles `tasks/dsh_profiles/{headless,web}.cordis.patch.yml` name
`OPENCODE_GO_API_KEY_2` and add the same two headers (a fixed `re-dsh-<profile>-profile` session); copy them over
`~/.dsh/profiles/*/cordis.patch.yml` to install. Whether dsh's pi-ai route keeps a configured `User-Agent` (rather than
its SDK's own) is not verified. Tests: `python -m pytest -q reality_engine/tests/test_llm_go.py`, plus the per-file
runs listed in L2.

### L3. Per-worker RAM cut (T-171)

Code workers no longer start the data-gather MCP server (saves ~76 MB/worker); data jobs and `start_job` data jobs
keep it. `reality-data` lazy-imports duckdb and caps its SQLite page cache (32 MB) and mmap (64 MB). Per worker, before (measured 10 Nov by Eagle) / after (worker estimate corrected by the independent review):

| Process in worker tree | Before (MB) | After (MB) |
|---|---:|---:|
| dsh node | 230 | 230 |
| sandbox + subprocess node | 130 | 130 |
| reality-data MCP (independent review: 92 -> 83 MB after import, 243 -> 236 MB after 20 calls) | 210 | ~205 |
| code-tools MCP | 77 | 77 |
| data-gather MCP | 76 | 0 (code workers) |
| harness + supervisor python | 70 | 70 |
| **Total** | **~793** | **~710** |

Steps 1-2 save about 80 MB per worker (almost all from dropping data-gather; the cache caps barely move reality-data's RSS, review job 20261110T110227Z-9f4a169b, latency unchanged within noise, p95 0.85 s -> 1.06 s cold) and leave ~710 MB/worker, above the 450 MB target. Step 3 (one shared reality-data server over MCP
streamable HTTP on localhost, started once by the supervisor and reused by every worker, per-worker stdio fallback)
is not implemented because it needs changes inside dsh itself (node package) to point workers at an HTTP transport
instead of spawning stdio; design: supervisor starts `plugins/reality-data/server/server.py --http 127.0.0.1:PORT`
once, writes the port into the per-run patch instead of the stdio command, and workers fall back to stdio when the
shared server is unreachable. Tools unchanged: reality-data and code-tools calls still pass.

**Data helper opens nothing at start (24 Dec 2026).** `plugins/reality-data/server/server.py` opened every database when a session began. Now a database is opened by the first question that needs it; `REALITY_DATA_WARM=1` brings the old start back. Measured on the PC, one server: idle private memory 563 -> 73 MB, resident 306 -> 88 MB; first `resolve` 1.9 s instead of 0.3 s, first `pilot3_fact` 11.8 s instead of 3.1 s, later calls the same. A running session keeps its old server until it restarts.

**Company-data questions queue (24 Dec 2026).** Each store has one shared SQLite connection, but the client may send several calls at once: 9 of 11 simultaneous `pilot3_*` calls came back as `internal_error`. `_safe_one` in `plugins/reality-data/server/server.py` now runs calls on `_p3`, `_sem`, `_tech`, `_catalog`, `_universe` and `_ratings` one after another; 11 of 11 equal the one-by-one answers, slowest 1.6 s. A database fault in the rating lookup is now an error, never "not found". A new tool on those modules must use `_safe_one` (`plugins/reality-data/tests/test_one_call_queue.py`).

### M. Doc review loop and session hooks (T-045)

`reality_engine/scripts/doc_review_loop.py` reviews docs with fresh Haiku 5.5 sessions (`claude -p`, medium effort, tools Read, Grep, Glob and Edit only). The queue is `git ls-files` minus `tasks/handoff/DOC_REVIEW_PROGRESS.csv`, smallest first, so a killed run resumes. It refuses to run on `main`.

- **Size:** a batch is at most 90,000 characters and 12 files; a larger file is split across sessions. A session whose context reaches 95,000 tokens is killed and retried at half the size.
- **Guards, in code:** edits outside the batch, new files, deletions and a net cut above 40% of a file are reverted. Rulings, the bank and its source files, the archive and the tracker are never sent; `tasks/ar_study/text/` is recorded as generated, unread (the folder itself was deleted 3 Nov 2026).
- **Stops:** usage limit sleeps 15 minutes; 3 failures in a row, or $25 estimated at list price, stops it. The log's last line starts `DONE`, `STOPPED` or `PAUSED`. The estimate leaves out sessions killed at the context limit, which report no cost.
- **Overnight:** `reality_engine/scripts/doc_review_keeper.py` restarts the loop 20 minutes after a failure or crash, at most 12 times, with no model call. Done, the budget stop and a file too large for a batch end it, with a `KEEPER ended` line in the log. Each restart counts its $25 afresh.
- **Blind spot:** the reader sees a worktree with no gitignored files and cannot read the archive, `.tmp` or the dsh runtime folder. The first run wrote false "not in the repo" notes from this, so the prompt now forbids that claim; check any such note against the main checkout before merging.
- **Archive:** `--archive` reviews only `tasks/archive/`, with Read, Grep and Glob and no Edit: archived records are history, so each file is kept or proposed for deletion. Owner lifted the archive read rule for T-045 on 2 Nov; the loop drops it from the worktree's `.claude/settings.json` only (hidden from git with skip-worktree) and puts it back when the run ends. The rule stays on `main`. First run, 2 Nov: 78 files in 9 sessions, 56 kept, 22 finished briefs deleted after Opus checked that nothing outside the archive names them.

`reality_engine/scripts/session_hooks.py` holds two hooks. `stop` blocks one stop while `job_watch` reports a stalled job, while an unreviewed `FINISHED, NEEDS REVIEW` or `ENDED BADLY` line is shown, or while a job runs with no live `job_watch wait` recorded in `.tmp/job_watch_wait/<pid>.json` (section L); it reads the uncapped line list (so a review ranked below the 12-line prompt cap still blocks), never blocks twice in a row, never inside the loop, and never waits itself. `precompact` prints what a summary must keep. Tests: `python -m pytest reality_engine/tests/test_doc_review_loop.py reality_engine/tests/test_session_hooks.py -q`.

The stream/context runner is shared with the T-048 gap loop: `reality_engine/scripts/session_runner.py` owns `child_env`, `context_of`, `build_cmd`, `run_session` (process, stream-json parse, usage, tool calls, the 95,000-token kill) and `estimate_cost` (a killed session's cost from its tokens at Haiku 5.5 list price when no `result` event arrived); `doc_review_loop.run_batch` keeps only the doc queue and its prompt. Its tests still pass unchanged.

### N. One-company gap loop (T-048)

`reality_engine/gap_loop/` answers one company's question bank in rounds, finds why each answer failed, fills the gap by extraction from the company's own documents or by a formula on stored numbers, and answers again. KEC is the first company; `--company BAJFINANCE` and `--company HINDALCO` run the same loop on those two (T-048, 2 Nov; `--company` defaults to KEC). Cheap models do the work and it escalates only on repeated failure. `reality_engine/gap_loop/__main__.py` is the `python -m` entry and calls `loop.main`. Sessions start through `reality_engine/scripts/session_runner.py` in a new console that is hidden (`hidden_console`), so the Bash and Python calls they make open no windows on this laptop; start the loop itself hidden too (`Win32_Process.Create` with `ShowWindow=0`, or `pythonw`). Each live session also keeps `C:\Users\user1\.claude\headless-sessions\<pid>.json` (model, label, a one-line description of the work from `tiers.describe`, start, last step, peak context, tool calls and the last Bash command; `Heartbeat` in the runner, removed when the session ends), which the `headless-sessions` Claude Code mod shows above the prompt and as `claude -p: N running` in the status line.

```bash
python -m reality_engine.gap_loop --sandbox D:\RealityEngine\sandbox\kec_loop --dry-run
python -m reality_engine.gap_loop --sandbox D:\RealityEngine\sandbox\kec_loop --prepare-only
python -m reality_engine.gap_loop --sandbox D:\RealityEngine\sandbox\kec_loop
python -m reality_engine.gap_loop --sandbox D:\RealityEngine\sandbox\kec_loop --ledger-summary \
    --opus-transcript <managing session .jsonl> --since <ISO time>
python -m reality_engine.gap_loop --sandbox D:\RealityEngine\sandbox\bajfinance_loop --company BAJFINANCE --prepare-only
python -m reality_engine.gap_loop.keeper --sandbox D:\RealityEngine\sandbox\kec_loop \
    --log D:\RealityEngine\sandbox\kec_loop\logs\loop.log [--wait-pid N]
```

**Companies (`--company`, `reality_engine/gap_loop/company.py`).** `COMPANIES` holds one frozen `Company` per symbol: `symbol`, `name`, `isins` (a tuple), `bse_code`, `db_name`, `questions` (relative to the sandbox) and `raw_sources` (the `D:\RealityEngine\raw` folder the PDFs came from). `main` calls `company.activate(symbol)` once; every module then reads `company.current()` for its ISIN filter, symbol, BSE code, database name, prompt names, the `job_watch` name (`<symbol lower>_gap_loop`), the HP sandbox (`C:\RE\sandbox\<symbol lower>_loop`) and the DeepSeek write scope. An unknown symbol stops the run with `STOPPED unknown company`. The configured companies:

| `--company` | Database | ISINs (all copied) | BSE code | Sandbox |
|---|---|---|---|---|
| KEC (default) | `kec.db` | `INE389H01022` | 532714 | `sandbox\kec_loop` (unchanged) |
| BAJFINANCE | `bajfinance.db` | `INE296A01032`, `INE296A01024` (changed 2025-06-16 at the split) | 500034 | `sandbox\bajfinance_loop` |
| HINDALCO | `hindalco.db` | `INE038A01020` | 500440 | `sandbox\hindalco_loop` |

Every store copy filters with `isin IN (?,...)` over all the company's ISINs (`prepare.store_copies`, `prepare.duck_copies`), except `shp_index`, which also takes the rows of the company's own symbol whose `isin` is NULL (T-214: an older NSE feed left 1,654 rows for 78 symbols with no ISIN, and a build filtered on ISIN alone came out with an empty `shp_category`). The `ann` copy filters on the symbol. KEC's own site-transcript manifest is read for KEC only. Each company's sandbox holds `raw\history\` (copied, not moved, from `D:\RealityEngine\raw\pilot60_history\<SYMBOL>\`, keeping its subfolders), `questions\` (written by Opus, never by the loop or prepare), `state\`, `logs\` and `reports\`. `--prepare-only` needs no question file, so a sandbox can be prepared before its bank exists; every other command needs `questions\<company's questions file>`. The KEC dry run prints the same plan as before this change. The prepare stage reads the read-only stores from `REALITY_DATA_ROOT` (default `reality_engine\data`), so set it to the checkout that holds the stores when running from a worktree. The `KEC_GAP_LOOP` environment variable keeps its name for every company (the session-title hook looks for it); the HP sandbox and the database copy sent there follow the company.

The dry run prints round 1's units, sizes and tiers and calls no model. A real run first executes the prepare stage (code only, no model); `--prepare-only` runs just that stage and prints its counts. Claude starts a real run after review; the loop never edits `questions\` and never writes outside the sandbox (the job_watch state file is the one exception the ticket asks for).

- **Prepare, before round 1** (`prepare.py`, code only, no model, idempotent). Raw `reality-data` replies cannot fit a 100k session, so Python does the bulk work once: every PDF under `raw\` is read page by page with `fitz` into `kec.db` `doc_text` (a page under 50 characters of text is stored `method='needs_ocr'` with empty text, OCR being a fix-stage job), an FTS5 index (`doc_text_fts`, trigger-synced) covers the text, a `docs` row per file carries `doc_key` (path under `raw\`), doc type, title, filing date and `known_at`, and KEC's rows are copied out of the read-only stores the server reads (via `reality_engine.db.readonly.connect_ro`), each copy recorded in `sources` with its source table and key. A held PDF is dated from BSE's `bse_announcements.ann` (file stem = NEWSID, else the attachment name; the sandbox's `history\` names are NEWSIDs, not attachment names), from `corporate_documents` (publication/dissemination dates only: `doc_date` is the crawl date), or from KEC's site `_manifest.json` / `_known_at.json` by sha256. A file that cannot be dated gets `known_at` NULL and cannot back an as-of answer. Every step skips what is done, and the stage appends one `tier=0` `prepare` unit to the ledger with files, pages by method, rows per table and seconds. It stops the run before any answer when more than a third of the PDFs under `raw\history` are undated.
- **Tiers.** Tier 1 is one fresh `claude -p` Haiku 5.5 session per unit (batch of at most 5 questions, `--effort medium`, stream-json, kill at 95,000 context tokens) whose strict MCP config holds no servers at all, so no `reality-data` call can fill the context; it reads `kec.db` only, with small SQL (always `LIMIT`) and FTS queries run through Bash/Python. A unit fails only on a malformed report (no valid JSON, a qid missing, a bad status or gap type, a qid that is neither one of the unit's questions nor in the company's bank) or an over-limit kill; it halves after each over-limit kill (the half left over is queued; the check then expects only the half's questions, `loop.run_unit` passes `u=current` to the accept function) and goes to tier 2 after 2 failed Haiku attempts. The prompt (`tiers.answer_prompt`) caps each command at about 20 rows and 2,000 characters. Answer and re-answer units run 4 sessions at once (`loop.PARALLEL`, threads with their own SQLite connection, WAL mode, 30 s busy timeout); fix units run one at a time so each ledger row's added rows are its own. Round 1 resumes: a restart skips questions that already have an answer row. A computed answer lists only its stated inputs in `numbers` and gives the result and formula in the sentence (`tiers.answer_prompt`); `checks.measure_family` matches whole words, since "operations" once read as a percentage. `checks.check_number` reads a currency prefix glued to digits ("INR993 crores"), plural suffixes ("Crores", "lakhs") and "80%"; a money unit passes a contract that names another money unit. `--hp-slots N` adds N answer sessions on the HP laptop (`reality_engine/gap_loop/remote.py`): before each answer stage a SQLite backup of `kec.db` is copied to `C:\RE\sandbox\kec_loop` with scp, the prompt goes over as a file and is piped into the HP's `claude -p`, and stream-json comes back over ssh; fix units stay on this laptop because they write. The HP CLI signs in from its own `CLAUDE_CODE_OAUTH_TOKEN` user variable, which Owner set; the loop never handles a key. Every session's full stream-json (each tool call with its whole command and result) is kept in `state\transcripts\<unit>__<model>__<start>.jsonl` (`tiers.transcript_path`, `run_session(transcript=...)`), with the scripts sessions wrote under `state\<unit>\`; the ledger keeps only the first 200 characters of each command. These are the record for mining the query patterns and the schema; `tiers.fix_prompt` makes every script start with `SOURCE:`, `METHOD:` and `FIELDS:` lines so the extraction methods can be catalogued and rerun over all raw records. `--recheck` re-runs the current checks on unverified rows with no model call and stores the ones that now pass as answered (`rechecked: true`). A row citation passes when the value is in the row at a money scale (crore against million, lakh or rupees) or inside a text field such as an announcement headline; an answer's `known_at` comes from the cited page's filing record; `9MFY26` and `H1FY27` are periods. A fix unit's proposals are checked line by line (`loop.accept_fix`): a bad line is counted as rejected and the rest are stored. A proposal with `table` and `rowid` is checked by `checks.check_row_fact` against that row and stored in `row_facts` (T-048 fix, 2 Nov: Hindalco's row proposals had failed on "page not in doc_text"); one without them is checked against its `doc_key` and `page` and stored in `facts`. `known_at` is taken from the cited row's or page's filing record, never the model. A valid formulas file is stored even when every fact fails, and the unit fails only when nothing at all is stored. `store.add_formula` stores list inputs as JSON text, and `loop.main` writes its `STOPPED` line with the failing source line to the log as well as stderr. Tier 2 is one fresh Sonnet 5.5 session at medium effort (`tiers.run_tier2_sonnet`, same tools and 95k kill; Owner, 2 Nov). The older DeepSeek tier 2 (`tiers.run_tier2`, the `Manager.start_worker` function behind the dsh-worker MCP, imported from `plugins/dsh-worker/server/core.py`; a peak-hour refusal queues the unit) is kept but is no longer the default. Tier 3 writes one line per question that got no valid row to `escalations.jsonl`, with its last check reason and everything tried, and the loop moves on; the run registers its log with `job_watch add` so the managing Opus session sees it.
- **Dsh workspace limit (DeepSeek tier 2 only).** `start_worker` refuses a workspace outside the repository, so a tier-2 unit starts at the repo root with `write_scope='data'` (danger-full-access), `confirm_repo_root_write=True` and `approved_by="Owner, 2 Nov: full permissions inside the T-048 sandbox"` so the job record says who approved that write, and a brief that pins every write to the sandbox. The dsh job record carries tool calls but no token counts, so the ledger writes `tokens: null` with a note instead of guessing.
- **Checks, in code, before a row is stored or an answer counted** (`checks.py`): a number cites either a `doc_text` page or a row of the sandbox's `kec.db`. A page: the quote occurs on it; the number occurs in the quote (Indian digit grouping and crore/lakh/million words; a period before a number only disqualifies when a digit precedes it, so `Rs.1,23,456 crore` is read and `1.56` is not split); `known_at` is the page's filing date and not after the as-of date. A row (`table` + `rowid`): the loop reads that row with `store.row_lookup`, and the number, and the quote when one is given, must occur in it (a numeric column counts as its own text, so `7540000000.0` is a quote of that column); the row's own `known_at` must equal the answer's and not be after the as-of date. Both need a measure, a unit that suits it (margin is a percent, order book is money, and `contracts.CONTRACTS` units are reused when a measure is named there) and a stated period. A malformed report fails the unit; a number that fails a check leaves its row stored as `unverified` with that reason, not counted as answered, and the next round fixes or re-answers it. (T-051, 3 Nov: `loop.accept_answers` also reads the company's bank through `loop.bank_questions`; a report row whose qid is neither one of the unit's questions nor a bank question is rejected in the `invalid` map, exactly like a missing row or a bad status, and the loop stores nothing from that report — the T-048 Hindalco run had stored an answer for `HINDALCO029b`, a qid in no bank. A bank qid outside the unit stays a real question: it is checked against its own booked `as_of` and stored. Tests: `test_a_qid_outside_the_unit_and_the_bank_is_rejected_and_never_stored`.) (T-048, 2 Nov, for Hindalco and Bajaj Finance: units are normalised for case, spaces and hyphens, so `INR_crore` is `inr_crore`; USD, lakh and crore money units, `<currency or cents>_per_<quantity>` rates, volume, count and `date` units are known; USD converts only to a USD money unit and is read in its own scale; rate phrases such as cost of funds, credit cost, loan loss to average, yield, NIM, ROA, ROE, GNPA, NNPA, coverage and margin are percentages, `per share` and `face value` are money, and `share` beside a money word has no measure family, so its unit is not fit-tested; periods accept `Dec-2025`, `12-month trailing`, `trailing twelve months` and `LTM`.)
- **Gaps and fixes.** A `not_found`/`partial` answer carries one gap type: `text_missing`, `not_extracted`, `needs_formula`, `wrong_store` or `absent`; `unverified` is assigned by the loop, never reported by a model. Fix units are one group per gap type, at most 10 questions each, so 25 questions of one type are three units (absent is recorded, not fixed). Extraction scripts write page text straight into `doc_text` but only propose facts/formulas under `state\proposals\`; the loop checks and stores them, so a model never writes `facts`, `formulas` or `answers` directly.
- **Rounds.** Round 1 answers all 100 questions; each later round runs the fix units and then re-answers only the questions not `answered` plus the first 10 answered as a regression. At most 5 rounds, and two rounds in a row that close no gap stop it with `DONE`. A round with no re-answerable question also stops it.
- **Sandbox layout** (`D:\RealityEngine\sandbox\kec_loop\`): `questions\` (read-only bank), `raw\` (KEC PDFs), `kec.db` (`doc_text` + `doc_text_fts`, `docs`, `sources`, the copied KEC tables `ar_facts`, `deck_figures`, `results_filings`, `results_quarterly`, `concall_items`, `px_nse`, `px_bse`, `shp_index`, `announcements`, and the loop's own `facts`, `row_facts` (facts cited as a row, not a page), `formulas`, `answers`), `state\` (`ledger.jsonl`, `mcp.json`, proposals, tier-2 unit results, scratch scripts), `logs\loop.log`, `reports\round_N.xlsx`, `escalations.jsonl` (one line per escalated question).
- **Ledger and reports.** Every unit attempt appends one row to `state\ledger.jsonl` and to the `ledger` sheet of that round's `reports\round_N.xlsx`: tier/model, times, attempt and outcome, input/cache-read/cache-creation/output/thinking tokens and cost, tool calls by name, Bash lines cut to 200 characters, method tags the loop proves from the run (`script_text`, `ocr`, `model_read` with read pages, `sql`, `formula`, `labelling`), pages by code against pages read by the model, rows added per table and files written. `cost_usd` is the session's own `result` event `total_cost_usd`; when the session is killed before that event, the cost is estimated from its token counts at Haiku 5.5 list price (`session_runner.estimate_cost`, from the repo's `tasks/kilo_model_pricing_2026-10-12.csv` row: $0.10/M in, $0.50/M out, cache read 0.1x and cache write 1.25x the input price) and the row carries `cost_estimated: true`. `--ledger-summary` totals these per tier and method and gives tokens per question answered; `--opus-transcript` with `--since` adds the managing session's usage blocks so the summary spans all three tiers.
- **Stops and guards.** `$15` estimated Haiku list price per run. A usage-limit reply (`session_runner.LIMIT_PATTERN`, case-insensitive: "hit your 5-hour limit" or "hit your weekly limit", "usage limit", "limit reached", "rate limit", 429, "overloaded", "· resets <time>") sleeps 15 minutes and retries the same tier, on tier 1 and tier 2 alike; it is not an attempt and never escalates (Sonnet tier-2 sessions count toward the same estimate). The 8th such reply in a row in one unit (`loop.MAX_LIMITED_REPLIES`) logs `PAUSED usage limit`, stops the run with exit 5, and a rerun resumes; the unit's rows so far are kept in the ledger. No network fetch and no paid embedding, never `D:\Owner_Private` or a key file, never a write outside the sandbox. The run refuses to answer when the prepare stage leaves more than a third of the `raw\history` PDFs undated. The keeper restarts the loop 20 minutes after a crash at most 12 times. Log lines end with `DONE`, `STOPPED <reason>` or `PAUSED`. Tests, no model call: `python -m pytest reality_engine/tests/test_gap_loop.py reality_engine/tests/test_doc_review_loop.py -q`.

### O. pilot3 database (T-049)

`reality_engine/pilot3/` builds ONE SQLite database by scripts only (no model, no network), so the pilot questions are answered by plain SQL; it began with KEC, BAJFINANCE and HINDALCO, and since T-056/T-090 the `pilot3_*` tools serve every company the chosen store's `company` table holds (T-203: the store routed by `REALITY_PILOT3_STORES`, or the pinned `REALITY_PILOT3_DB`). Part A (the core, this section) is `schema.py` (DDL), `registry.py`, `stores.py`, `ratios.py`, `queries.py`, `oracle.py`, `call_dates.py` (transcript call dates, used by `registry.py` and `kpi.py`), `part_stamp.py` (T-218: one stamp per finished part, written by `build.py`) and `build.py`; part B (`kpi.py`, `transcripts.py`, `lexicon/`) is a separate worker's; part D is `statements.py` (below). `__init__.py` finds the read-only stores (`REALITY_DATA_ROOT`, else this checkout's `reality_engine/data`, else the main checkout's) and sets `REALITY_DATA_ROOT` before `gap_loop.prepare` is imported.

```bash
python -m reality_engine.pilot3.build --out .tmp/pilot3.db --part all    # registry | ocr | pages | stores | comparatives | preferred | ratios | extract | kpi | transcripts | segments | guidance | notes | checks | all; 484 s on 4 Nov 2026 (23,558 pages) before the ocr part; a first OCR run adds up to --ocr-max-seconds (540)
python -m reality_engine.pilot3.doc_canary --out .tmp/canary --per-cell 3 --seed 0   # unseen companies x doc type x year; a >=20% drop against the previous summary prints
python -m reality_engine.pilot3.oracle --db .tmp/pilot3.db --tables core [--detail]
python -m pytest reality_engine/tests/test_pilot3_core.py -q              # 26 tests; the 2 integration ones build the real db (marked slow, about 8 min)
```

- **Tables** (every fact row carries symbol, isin, period, basis, value, unit, scale, `known_at` from the filing record, and its source: doc + page, or source db + table + rowid/file). `company` (every ISIN a symbol has had: `symbol_isin_history` plus ISINs only other stores use, e.g. shareholding under `INE296A01016` / `IN9038A01010`), `doc`, `doc_page` + FTS5 `doc_page_fts` (copied from the collector's pages.db, the sandbox pages only for documents pages.db lacks; no PDF re-read; a `needs_ocr` page takes the OCR text and its `ocr_conf` from the build's own `<stem>_ocr.db` (`--part ocr`, T-121) or an explicit `build.py --ocr-db`, method `ocr_rapid`), `share_capital` (paid-up / face value per filing, plus split / bonus events and ISIN windows), `fin_quarter_xbrl` (every quarter of `results_xbrl.quarterly`, both bases, 21 XBRL items, long form; revised filings stay as separate rows keyed by `known_at`), `fin_annual_line` (closed caption lexicon over `ar_facts`, `stores.LEXICON`, plus the part D XBRL / deck / annual-report rows below; columns `definition` = reported / xbrl_reported / xbrl_derived / company_stated and `period_type` FY / H1 / Q), `dividend_event`, `price_delivery` (NSE and BSE daily OHLC, delivery, cumulative split factor and adjusted close, from the truth snapshot), `shp_category` (`shp_index` promoter/public per quarter plus holder categories from `D:\RealityEngine\raw\nse_shp_xbrl_pilot` parsed with the stdlib; 2025-05 taxonomy files give fractions, normalised to percent by checking promoter + public ~ 1; `pct_base_shares` / `pct_basis` name the share count the printed percentage is on, T-088), `shp_holder` (the named holders of each quarter from the typed-member contexts of the same files, one row per category and name, a persons-in-concert disclosure in its own `pac_*` category with `pac_name` so it never enters a category sum, the holder's pledged count; T-088), `shp_pledge` (the promoter encumbrance block per quarter: the file's pledge / NDU / other flags, promoter and pledged shares, the printed pledged percentage - of the promoter group's own holding; T-088), `formula` + `ratio_panel` (derived, `is_derived=1`, `formula_id`, `input_refs`, `known_at` = latest input), `valuation_daily` (market cap, trailing EPS restated to the day's share basis by the cumulative split factor, P/E; P/B, EV/EBITDA and dividend yield fill only where `fin_annual_line` has net worth, net debt or dividend per share), and `guidance` (one row per forward-looking numeric target; extractor and rules in O6). **Transcript dates (T-049 review, 4 Nov 2026):** a transcript's `filing_date` and `known_at` are raised to the call date printed in its first pages (`reality_engine/pilot3/call_dates.py`, `known_at = max(filing record, call date)`), because a filing record can date a transcription before the call it transcribes — KEC's Q4 FY26 call, held 18 May 2026, carried the company-site publish date 18 Feb 2026 and answers dated the call from it. `python -m reality_engine.pilot3.call_dates` prints the table (doc_key, stored filing, stored known_at, call date in the text, new dates) for every held transcript and lists the ones no call date was read for: 142 transcripts, 0 unread, 3 filing dates raised (all KEC), 0 known_at raised on 4 Nov 2026.
- **Reads go through the gap loop's copy specs** (`prepare.store_copies`) widened to all ISINs (and `shp_index` to the company's own symbol where `isin` is NULL, T-214), so the SQL is not duplicated. Rows are read from the real stores, not the sandbox copies, so the one-year window of the sandbox `results_quarterly` is gone (28-31 quarters per company).
- **Definitions.** EBITDA = pre-exceptional PBT + finance cost + depreciation - other income (matches KEC's own 291 crore for Q1 FY27); no EBITDA / EBIT metrics for BAJFINANCE (a lender's finance cost is its cost of goods). FY values are sums of the four filed quarters; FY basic EPS is the sum of quarterly EPS (approximation, noted in `formula`). Company-defined EBITDA (Hindalco FY26 38,097 crore, KEC Q1 FY25 margin 6.5%) differs from the XBRL-derived one and shows as a mismatch, not a failure to fix quietly.
- **Oracle** (`oracle.py`): the newest `status='answered'` row per qid of each sandbox is the reference; `T048_QUESTION_COVERAGE_2026-11-03.xlsx` maps a question to its table; each number of the answer becomes one fixed SQL shape of `queries.py` (`px_on`, `px_extreme`, `fin_quarter`, `fin_annual`, `shp`, `shares`, `ratio`, `valuation`), compared at 0.5% (or half a unit of the oracle's last printed decimal) across crore / million / rupee scales. Numbers whose inputs sit outside part A (AUM, order book, segment EBITDA) are counted apart. First run (3 Nov 2026), questions / reproduced / mismatched / not reachable: ratio_panel 55 / 23 / 1 / 31, price_delivery 21 / 21 / 0 / 0, fin_quarter_xbrl 18 / 14 / 0 / 4, fin_annual_line 25 / 18 / 3 / 4, shp_category 9 / 4 / 0 / 5, valuation_daily 3 / 3 / 0 / 0 (not reachable = a missing table or a question with no check-passing answer).
- **Part D (T-049 D, 3 Nov 2026): the unreachable questions closed by script.** `statements.py` (new) adds, with no model and no network:
  - *XBRL balance sheets, cash flows and annual P&L* into `fin_annual_line` (new columns `definition`, `period_type`): year-end (`FYyy`) and half-year (`H1FYyy`) filings of `results_xbrl.db` (`facts`, contexts `OneI` and year-to-date durations; consolidated and standalone; BAJFINANCE from the NBFC and integrated taxonomies). `definition='xbrl_reported'` = a tag as filed; `'xbrl_derived'` = sum or difference of filed tags: `net_worth` (equity attributable to owners), `total_borrowings` (non-lender: current + non-current; lender: borrowings + debt securities + subordinated + deposits, matches the 4,35,112 crore the call quotes), `net_debt` (borrowings - cash - other bank balances - current investments; not for a lender), `net_debt_all_investments` (the same less non-current investments too, written only when that tag is filed; MARUTI-083: a treasury held in non-current debt funds made plain net debt overstate leverage, so answers give both and say which a ratio uses; `pilot3_ratio(ev_ebitda)` adds `net_debt_all_investments` and `ev_ebitda_all_investments` to each row's inputs and a note when the two differ by more than 10%), `capital_employed` (assets - current liabilities), `capex` (-(PPE + intangibles purchases), cash-flow sign), `trade_receivables`. Values are rupees (`scale` 1); `doc_key` = the XBRL file, `source_rowid` = `file#facts rowid`, `known_at` = dissemination time.
  - *`company_stated`* rows beside the derived ones, never merged: (a) the `stores.LEXICON` now also picks the company's own ratio-note measures from `ar_facts` (net debt including acceptances, total debt including leases, net working capital days, debtor days, ROCE, ROE, net debt / EBITDA) and keeps blank-basis rows as `basis='not_stated'`; (b) `build_company_stated` reads deck / call / press-release / result pages by script: table rows (a label line followed by numeric lines, mapped to the nearest period-token header group only when the column counts agree, `%` columns dropped) and sentences ("EBITDA margins have increased by 70 bps to 6.5%", "net debt, including acceptances is at INR 6,722 crores"); quarter rows have `fiscal_year` `QnFYyy`, `period_type` `Q`. A plausibility gate drops mis-mapped segment rows (EBITDA within 25% of the XBRL-derived one, margin within 3 points, net debt within 40%, leverage 0-15x); the build log prints how many were dropped. Pages come from this database first, then from the collector's `D:\RealityEngine\pilot3\pages.db` (opened read-only, optional); a page used from there is copied into `doc` / `doc_page` so the quote can be checked here.
  - *Annual-report statement pages* (`build_ar_statements`): consolidated / standalone cash-flow and balance-sheet pages of annual reports that `pages.db` holds and this database does not (the Hindalco FY26 report filed 30 Jun 2026: 28 rows; its operating cash flow 10,250 crore equals the XBRL figure).
  - *Dividends*: `dividend_event` (NSE corporate actions, one row per event; final / special by ex-date April-September belongs to the year that closed in March, interim October-March to the year closing next March; `known_at` = broadcast date or the ex-date, which is later than the declaration) and the per-year `dividend_per_share` / `special_dividend_per_share` lines (as declared on the then share basis, so Bajaj FY25 shows 44 + 12 before the split).
  - *Lender quarter fields* in `fin_quarter_xbrl`: `interest_income`, `impairment_financial_instruments`, `fee_commission_income / expense`, `net_interest_income` (= interest earned - finance costs, `is_reported` 0) for BAJFINANCE; the NBFC and integrated taxonomies both use `InterestEarned`, `FinanceCosts`, `ImpairmentOnFinancialInstruments`. Fiscal-year sums of them are in `ratio_panel`.
  - *Balance-sheet ratios* in `ratio_panel` (FY and H1 periods, formulas F_BVPS, F_DE, F_ROE, F_ROA, F_ND_EBITDA, F_ROCE, F_REC_DAYS, F_INV_DAYS, F_PAY_DAYS, F_NWC_DAYS, F_CUR; closing balances over trailing-four-quarter flows, 365-day year; ROCE uses closing capital employed; ROE uses average owners' equity (opening + closing)/2 when the opening net worth is held, otherwise closing net worth labelled basis=closing_equity). `valuation_daily` now fills P/B, EV/EBITDA from the XBRL-derived net worth and net debt, and dividend yield from the trailing-12-month dividends restated by the split factor.
  - *Lender NIM (T-051, 3 Nov)*: formula `F_NIM` / metric `nim_pct`, lenders only (Bajaj Finance, `ratios.LENDERS`), in `ratio_panel` beside the other balance-sheet ratios: the period's quarterly `net_interest_income` (from `fin_quarter_xbrl`, itself derived as interest earned - finance costs) summed, annualised by x4/n quarters and divided by the average of the balance-sheet `loans` at the period start and end (`fin_annual_line`, `xbrl_reported`; kpi-series AUM is too stale to use — its newest `aum` row is `known_at` 2024-01-29). `is_derived=1`, `formula_id='F_NIM'`, and `input_refs` names every quarter and both loan-sheet rows; `known_at` is the latest input. A NIM the company states itself stays its own `kpi_series.nim_pct` row, never merged into the derived one. `book_value_per_share` (F_BVPS) has FY25 and FY26 rows for all three companies where net worth and a share count exist (Bajaj FY26 183.34 on the post-split share count, FY25 1557.43 pre-split, as filed); `roce` (F_ROCE) has them for KEC and HINDALCO, and is deliberately absent for BAJFINANCE because a lender has no EBIT here (finance cost is its cost of goods).
  - *Shareholding*: the 2025-05 taxonomy files for every quarter to 30 Sep 2026 are already in `D:\RealityEngine\raw\nse_shp_xbrl_pilot` (their header has no `Symbol`, which hid them); the category aliases (`MutualFundsOrUTI`, FPI category one / two) were missing, and `fpi_total` is the pattern's own `InstitutionsForeign` line for those files (Bajaj 30 Jun 2026: mutual funds 9.63%, FII/FPI 20.21%). Nothing needs fetching. T-051 (3 Nov): promoter, mutual-fund and FPI holding by quarter answer in one query for all three companies, e.g. `SELECT quarter_end, category, pct FROM shp_category WHERE symbol='KEC' AND category IN ('promoter','mutual_funds','fpi_total') ORDER BY quarter_end`; `stores.MEMBERS` maps both taxonomy spellings, and `build_shp` keeps every ISIN in `symbol_isin_history`, so older rows sit beside the current ones: BAJFINANCE `INE296A01024` (2024-06-30..2025-03-31) beside `INE296A01032`, HINDALCO `IN9038A01010` beside `INE038A01020`. Coverage: promoter and public 23 / 20 / 22 quarters from 2021-09-30; the SHP-XBRL categories (mutual funds, FPI category one / two, `fpi_total`) 11 / 9 / 11 quarters from 2024-06-30. A quarter can carry two `promoter` rows when the `shp_index` copy and the SHP-XBRL parse are the same filing; `queries.shp` orders the XBRL row first, so an answer reads one value. Test: `test_shp_rows_under_an_older_isin_are_copied_to_the_symbol`. **T-088 (6 Nov 2026):** the named holders are read too (`shp_holder`: `NameOfTheShareholder` and its counts from the typed-member contexts, one row per category and name per quarter, the persons-in-concert twins under `pac_*` with `pac_name` so a category sum cannot count them twice), and `shp_pledge` keeps the file's pledge / NDU / other-encumbrance flags with the promoter rollup's pledged shares and printed percentage - which the corpus proves is of the promoter group's own holding, not of all shares (IDEA 2025-12-31: 11.84% of 27,702,778,543 promoter shares; 3.03% of the total). The printed percentage's base is stored on every `shp_category` row (`pct_base_shares`, `pct_basis`): the total, or the total less the `CustodianOrDRHolder` shares when the issuer has depository receipts (INFY 2026-09-30: 516,677,914 / 3,716,041,606 = 13.90%, not / 4,058,276,578 = 12.73%); of the 591 corpus files 571 print on the total, 11 only on the total-less-custody base, 9 match both and none match neither. The three shareholding tables keep their quarters from `compute_start` (T-088 window rule), so 2025-09-30 and earlier are back. Test: `reality_engine/tests/test_pilot3_shp_holder.py`. **T-162 (10 Nov 2026):** `shp_category.known_at` is the earlier of `shp_index.broadcast_at` and the NSE file name's own submission stamp (`SHP_..._DDMMYYYYhhmmss_WEB`, `stores._shp_known`), because the index time is sometimes a later re-broadcast (ADANIPORTS 2021-09-30 filed 20 Oct 2021, broadcast 7 Jan 2022) and a strict `as_of` dropped quarters already public. The stamp is on a 12-hour clock with no AM/PM, so an hour below 12 is read as PM, and it only wins when even that reading is over an hour before the broadcast (`known_at_source` = `file name timestamp (pm-safe)`). Measured on the live stores: 29 of 198 p20 filings, 25 of 150 u8 and 34 of 202 q12 move earlier, almost all by a day or more; they take effect at the next `--part stores` rebuild. Test: `test_shp_known_at_takes_the_earlier_pm_safe_file_stamp`.
  - *Oracle after part D* (questions / reproduced / mismatched / not reachable): ratio_panel 55 / 39 / 1 / 15 (was 23 / 1 / 31), fin_annual_line 25 / 23 / 2 / 0 (was 18 / 3 / 4), fin_quarter_xbrl 18 / 15 / 1 / 2 (was 14 / 0 / 4), shp_category 9 / 5 / 0 / 4 (was 4 / 0 / 5; the 4 left have no check-passing answer), price_delivery and valuation_daily unchanged at 21 and 3 of 21 and 3. The oracle also looks up `fin_annual_line` quarter rows and `not_stated` bases.
- **Still unreachable, and why.** Hindalco FY26 capital expenditure 31,619 and cash flow from operations 21,858 crore are the company's net-debt bridge chart (its operating inflow before interest and tax, capex incl. advances), whose bars are not in label order on the page; XBRL has 30,096 and 10,250 (kept as `xbrl_derived` / `xbrl_reported`). The 21,858 line is now read by its own sentence ("Healthy Cash flow from operations at ₹21,858 crore") and stored as a `company_stated` `cash_flow_from_operations` row beside the audited 10,250 (both definitions are right and a reader must say which); a bridge-chart rule for the bars would still need an arithmetic check (35,332 - 21,858 + 12,909 + 31,619 + 1,110 + 5,729 = 64,841). Bajaj Q1 FY26 "loan losses and provisions" 1,969 crore is a deck figure; the filed `ImpairmentOnFinancialInstruments` is 2,078 (standalone) / 2,120 (consolidated). 10 ratio_panel numbers (AUM, order book, cost of funds, segment EBITDA) and 6 quarter numbers belong to tables of the other sessions (decks, transcripts). Companies' own EBITDA from decks is read only where the table header and column counts agree; a deck page laid out as a picture (no text) stays unread.

### O2. pilot3 KPI and transcript extractors (T-049)

`reality_engine/pilot3/kpi.py` and `transcripts.py` fill two tables of the T-048 schema with rules only: no model, no AI OCR, no network. Lexicon in `pilot3/lexicon/*.yaml` (`orders`, `lenders`, `metals`, `common` = KPI labels with kind/unit/neg words; `dimensions` = segment words per company; `topics` = transcript topic tags and known management names). Regexes are YAML double-quoted strings, so a backslash is written twice.

```bash
python -m reality_engine.pilot3.kpi --out <db> [--symbols KEC,BAJFINANCE,HINDALCO] [--pages-db D:/RealityEngine/pilot3/pages.db] [--raw-root D:/RealityEngine/raw | '']   # ~6 min for all three with pages.db
python -m reality_engine.pilot3.transcripts --out <db>                                                              # ~10 s; reads the pilot3 db's own doc_page when it has one
python -m reality_engine.pilot3.transcripts --out <db> --profile <profile.json> --retag                               # T-194: re-tag stored statements in place, prints the `other` share before/after
python -m reality_engine.pilot3.events --out <db>                                                                   # T-194/T-197: rebuild the `event` table from announcement titles and first pages, with doc_type/title/body_excerpt
python -W ignore .tmp/kpi_oracle.py [--only kpi|sample|tr] [--detail]   # oracle report (needs both dbs in .tmp/)
python -m pytest reality_engine/tests/test_pilot3_kpi.py -q
```

- **Input.** Page text from `pages.db` (`doc` + `doc_page`, every held document of the company; `build.py` passes it as `--pages-db`) and, for the documents pages.db does not hold, from each `<sym>_loop/<sym>.db` (`doc_text` + `docs`, doc types deck, results, press_release, transcript, annual_report, announcement); PDF word positions for table/chart pages from `doc.source_path` (pages.db, else the sha256 copy under `decks_full/`) or `<sym>_loop/raw/<doc_key>` (sandbox), PyMuPDF. `needs_ocr` pages are skipped and counted; with `--ocr-db` (repeatable, one per company) the pages `pilot3.ocr` read are added with `method='ocr_rapid'` and `ocr_conf`. With `--raw-root` (default `D:/RealityEngine/raw`) it also reads the decks that `deck_figures` cites but neither source holds (`decks_full/<sha[:2]>/<sha>.pdf`, text layer only, doc_key `decks_full/...`, known_at from `deck_figures`); switch off with `--raw-root ''`. Read only the sandbox until 3 Nov 2026, the extractor read none of the 52 FY25-FY27 decks and results presentations in pages.db (`deck` 10/9/17 and `results` 7/4/5 for KEC / BAJFINANCE / HINDALCO), which is why Bajaj AUM, new loans, cost of funds and franchise and Hindalco shipments and EBITDA per tonne stopped around FY24. With `--pages-db` every one of them yields rows: KEC 16 of 17 (the 17th is a one-page audio link typed `deck`), BAJFINANCE 13 of 13, HINDALCO 22 of 22, and the FY25-FY27 rows go from 449 / 0 / 0 to 1,183 / 3,580 / 1,731.
- **`kpi_series`** rule ids in `extractor_rule`: `table_v1` (label row + period header row, values paired to header columns by x position; segment from a left-margin heading at or just below the row), `chart_v1` (bare number row over a period axis, titled by a short lexicon label with a unit; skipped when several series share one axis), `sentence_v1` (label ... value [unit] period [vs value period] in running text), `sentence_pair_v1` (period taken from the nearest earlier "A v/s B" header), `sentence_default_v1` (period = document reporting period; for a call or release that states a year-to-date span it is the year-to-date period the span closes on, T-129; lowest confidence, filter it out for strict use), `derived_cumulative_v1` (T-129: a missing flow quarter derived from the cumulative rows, `is_reported=0`, quote names both inputs). Rows: symbol, metric, dimension, value, unit, scale (1e7 crore, 1e6 usd_mn, 1e3 kt), period_type, fiscal_period (Q3FY24, FY24, 9MFY24), as_of_date, basis (consolidated / standalone / not_stated only), entity (the company's symbol or the named subsidiary: 'bhfl', 'bajaj_financial_securities'; T-088), doc_key, page, quote, known_at, raw_label, raw_value, `source_type` (the document type the row came from: deck, results, press_release, transcript, annual_report, announcement, so a reader can filter a call's number away from the deck's), confidence and conf_rank. A call's number keeps its own row at the bottom of the confidence order (`conf_rank` two ranks lower, floor 1: 1,399 transcript rows on 3 Nov 2026), so "INR1,600 crore" from a Q&A never ranks as the deck's order book. Metric names follow the schema; `credit_cost_bps` stores bps only (a % figure is converted x100, noted by raw_value). `usd_bn` is converted to usd_mn, mt to kt, and `MM` (the decks' million) is read as `mn`. A value whose quote is not a literal substring of the page text is never stored. **Period labels:** 31 March closes the Indian fiscal year, so a stock figure dated "as on 31 March 2026" is `FY26` with `as_of_date` 2026-03-31 (an explicit "Q4 FY26" header stays `Q4FY26`); a Q4 document (annual-results deck or call) defaults its unlabelled figures to the fiscal year, and a comparison-period mention ("last year in FY '25") never becomes the document's period. T-129: a call, release or deck whose own text states a year-to-date span ("for the period ended 30 September 2026", "nine months ended", "half-year ended", "H1/9M FYxx", "corresponding period") defaults a figure with no period of its own to the year-to-date period closing on the quarter its first pages name (Q1 -> Q1, Q2 -> H1, Q3 -> 9M); a Q4 document keeps FY, a figure whose own sentence names a period is untouched, and an annual report (or any document over 80 pages) passes `ytd=False`, so its pages keep the page's headline. SBI Life's Q2 FY27 call APE 117.5 bn is H1FY27 and the Q3 FY26 call's APE 185.2 / 168.8 bn and VNB 50.4 bn are 9MFY26. `kpi.derive_quarters` then writes a missing Q2/Q3/Q4 of a flow metric (Q2 = H1 - Q1, Q3 = 9M - H1, Q4 = FY - 9M, per symbol / metric / dimension / basis / unit, best non-quarantined reported input, skipped when that period's rows disagree by more than 1%); only the named flow set `_DERIVABLE_FLOW` is derived, never a stock. Measured on a pilot10 copy: 215 periods moved by the default rule and 47 derived rows written; the independent checker quarantines all 47 derived rows on the synthetic quote (blueprint 9j).
- **Segment mix tables (`mix_v1`, 4 Nov 2026).** A table whose title names the metric ("Business segment wise AUM - Consolidated") and whose rows are segment names is a mix: one row per line with the segment as `dimension`, the Total line as `total`. The value column is the latest period on the page, preferring the column whose entity heading ("Consolidated | BFL | BHFL") is the page's entity (`page_basis`), so the consolidated 31 Mar 2026 column is read and not BFL's or BHFL's. At least three segment lines are required, so a product sub-table (Home Loans / LAP under "AUM - Mortgages") is not mistaken for the mix. Two chart/text rules sit beside it: a donut chart's percentages are paired with its legend in printed order (`chart_v1`) under `<metric>_mix_pct` (`order_book_mix_pct` 63/27/7/2/1 from "Order Book – 31 Mar'26", `order_intake_mix_pct`, `revenue_mix_pct`), the run belonging to the nearest title with no other chart title between them; and a business-wise revenue bullet block ("•Revenues of Rs. 15,883 Cr" ... "T&D") stores one `revenue` row per segment. BAJFINANCE AUM at 31 Mar 2026 thus holds mortgage 1,62,077, consumer 1,04,485, rural 25,234, rural_sales 10,559, sme 51,570, commercial 33,839, auto 15,011, gold 17,831, urban_sales 37,430, las 33,247, 2w3w 4,288+8,325, cv_tractor 3,881, mfi 2,198 and total 5,09,975; KEC FY26 revenue holds T&D 15,883, civil 3,823, renewables 516, cables 2,217, transportation 1,555, oil_gas 258.
- **Segments and entities (T-049, 4 Nov 2026).** A segment word labels a table value only when the row's own label names it, when a text-only heading row above the row starts at or left of the table's first period column, or when the heading sits in the band above the period header and does not start right of that column. A page title ("Novelis, Aluminium and Copper Businesses"), a page footer, and a segment data row ("Copper 673 907 918") therefore no longer label the rows around them: the HINDALCO Q4FY26 / Q1FY27 consolidated EBITDA 11,197 and business-segment EBITDA 10,812 are `total`, not `copper`. In running text a segment word counts only inside the figure's own sentence; a share clause ("63% of our unexecuted order book") may look back 400 characters. KEC FY26 order book is 36,267 `total` and 23,000 `T&D`. `page_basis` reads the entity from the deck page heading ("Financial summary – Bajaj Housing Finance" → `bhfl`, "… – Bajaj Finance" → `standalone`, "Business segment wise AUM - Consolidated" → `consolidated`), so Bajaj's standalone AUM 3,72,986 and BHFL 1,40,706 are tagged instead of being `total` with an unstated basis.
- **T-192 (12 Nov 2026): the five wrong rows a grader caught, fixed as rules.** (1) `ratios._balance_ratios_rows` writes `roe` on the average of the opening and closing owners' equity when the opening year's `net_worth` is held, names both net-worth rows in `input_refs`, and uses closing equity only without it, labelled `basis='closing_equity'`. (2) EBITDA has one definition (F_EBITDA = pre-exceptional PBT + finance cost + depreciation - other income; forex is not a filed line, so nothing is derived for it), `pilot3_fact` serves the company's own printed EBITDA when `kpi_series` holds it for the period and basis (`_ebitda_rank`: the operating definition, "EBITDA (before forex and other income)", before one that also strips an operating cost such as "EBITDA before R&D"), and the derived `ratio_panel` row comes back as a labelled alternative; a margin's numerator and denominator are the same period's, and an annual period is never filled from a quarter (a transcript's default period is the quarter its filing record names — `transcripts.call_period_ok`/`filing_quarter` — and a bare number is never read as a period: `kpi.parse_periods`' `MON_Y` needs a word boundary, so "EBITDA Margin\n21.0%" is no longer March 2021, which is what hid the current column and stored the comparative 20.4% as Q1 FY27 where the deck prints 21.0%). (3) `share_capital.count_basis` is `filed_exact` (a shareholding pattern's own total) or `derived_from_capital` (paid-up capital / face value, rounded); `ratio` stays the split/bonus ratio of an event row, `known_at_source` keeps its provenance text, and `ratios._share_count`, `pilot3_holding` and the computed-input reader order a filed exact count ahead of a capital-derived one of the same date. (4) `guidance.entity` names the subsidiary, associate, joint venture or acquired company a target belongs to when the statement or the analyst question it answers (`transcript_question.entities`, matched by `answer_turn`) names one that is not the company and the store can prove it (`known_entity_names`: a `kpi_series.entity` or a related-party relationship; else the sentence itself calling it a subsidiary/associate/JV/acquisition; `guidance.foreign_entity`; no company or person name in code); an acronym, a metric, a benchmark or a plant/mine/project name is never an entity, and a candidate the store cannot prove leaves the row the group's with `entity_unsure=1` (round 4). `pilot3_guidance` serves only rows whose entity is empty; the call period comes from the filing record (`guidance.doc_period`, `transcripts.call_period_ok`), so a transcript filed 8 Aug 2025 is Q1 FY26, never Q1 FY31. Tests: `test_pilot3_ratios.py` (ROE average with both inputs; share count by `count_basis`), `test_pilot3_kpi_ratio_period.py` (the month-word period, the current column of the results block, the call period), `test_pilot3_preferred.py` (the printed EBITDA preferred with the derived alternative, the entity guidance row not served).
- **T-192 round 4 (12 Nov 2026): the round-3 review blockers, fixed as rules.** (1) **A live store built before a column existed is still read.** `ratios._share_count` names `share_capital.count_basis` only after `PRAGMA table_info` says it is there (else it falls back to `source_table='shp_category'`), `build_ratios` calls `schema.migrate` first (T-202: the numbered migration list, which adds the column and returns it to a store built before it), and `lookups_pilot3._has_column` answers from the store's `schema_version` on a migrated store and probes `_columns` on a version-0 one for read-only lookups: `pilot3_holding` / `_ref_input` / `pilot3_guidance` (`entity`, `entity_unsure`) no longer raise `no such column` on the six live stores, and an old store's shareholding-pattern rows still count as exact. (2) **An entity needs proof.** `guidance.known_entity_names` reads the subsidiaries from data (`kpi_series.entity`, `related_party_txn` relationship subsidiary/associate/JV); `foreign_entity` returns `(entity, unsure)` and skips an acronym (<=6 all-caps letters: NTI, LME, APE, AOV), a metric word and a plant/mine/project name; a candidate with no proof keeps the row the group's and sets the new `guidance.entity_unsure` (never hidden). The six rows the review found wrongly hidden stay group; Novelis/Bajaj Housing (KPI entity / related party) and Lannett (the question says "Lannett acquisition") stay entity rows. (3) **A call's forced quarter is only a default.** `kpi.sentence_rows(..., fallback_pers=...)`: a row whose sentence or table header names a full-year / nine-month / H1 / YTD span keeps it; a document that itself declares a YTD span keeps that for its unlabelled flows (SBILIFE VNB 32.7 bn H1FY27, not Q2FY27); a stock figure at a quarter end still takes the quarter end; and a year in the *previous* sentence no longer dates the figure (`_frame_period` searches the label's own sentence: AUROPHARMA's Q1 FY25 margin 21.4% is Q1FY25, not FY25). The statements reader refuses a table row cut by a change column (`EBITDA Margin 21.4% 22.3% -88 bps …` no longer pairs Q4 values with the FY header), and reads a table row's first column from its header block. (4) **Only a results/earnings call takes the filing quarter.** `transcripts.non_results_call` keeps an acquisition/investor-day call's `call_period` NULL (SUNPHARMA "Organon Acquisition Investor Call"); an unknown title keeps the old filing-record rule, and `guidance`/`kpi` pass the title. (5) **`pilot3_fact` is period-scoped:** a company-printed EBITDA is preferred only when `kpi_series` holds that metric for the asked period (`_kpi_covers`); otherwise the derived `ratio_panel` row answers. Tests: `test_pilot3_ratios.py` 17 passed (old 18-column `share_capital` through `_share_count` and `build_ratios`), `test_pilot3_preferred.py` 16 (period-scoped EBITDA route, old-store `holding`), `test_pilot3_kpi_ratio_period.py` 13 (four month-word probes, own-span/YTD fallback, previous-sentence year, cut table row, acquisition-call title), `test_pilot3_guidance.py` 46 (entity proof, known entities), each file run on its own with `--basetemp=.tmp/pt<n>`. Rebuild on copies (`.tmp/T-192_DIFF.md`): aurobindo ROE FY26 9.9 stated / 9.93 average, EBITDA FY25 6,605 via `kpi`, margin 20.8, Q1FY27 KPI 21.0, the 15% Lannett row entity-tagged, share count 575,377,895 `filed_exact`; pilot10 KPI keys touched 162 of 6,185 (2.6%, 99 period changes + 57 added + 6 removed), above the round's 2% review limit (period relabels; no live store touched).
- **T-192 round 5 (12 Nov 2026): the sentence's scope and the Q4 annual call.** (1) **The sentence's own scope beats the question's entity.** `guidance.sentence_entity` (used for prose targets and `project_capital_spent`) resolves the figure's scope from the sentence itself: the nearest entity named before the number wins; a sentence that names no entity belongs to the place it names (the company's own name, `standalone`/`domestic`/`consolidated`, a geography, or its plant/mine/project), and the question's entity is then not used; only a sentence with no scope at all inherits a question's entity, and only when the question names no group/geography scope of its own and the entity is proven (`kpi_series.entity`, a related-party subsidiary/associate/JV, or "subsidiary"/"acquisition" in the text); a sentence naming exactly one entity after the figure belongs to it. A name matches on its bare form (corporate suffixes dropped), so "Housing Finance" is not "Bajaj Housing Finance Limited", a speaker/analyst named in a statement's entity list is never an entity, and an unproved candidate still keeps the row the group's with `entity_unsure=1` (never hidden). This restores HINDALCO's four India-capex targets (12,000 FY27 p11, 15,000-17,000 FY28 p11, 10,000 p14, 8,000 p20) that an analyst question's "Novelis" tag had hidden. (2) **A Q4 call is the annual-results call.** `kpi._q4_annual_flow`: when a call filed Apr-Jun has the year as its document default, an unlabelled flow (revenue, PAT, EBITDA, APE, VNB, premium, disbursements, order intake, market share) keeps the fiscal year; a stock at the quarter end (AUM, order book, net debt, cash; `_STOCK_METRICS`) takes Q4, the same date as the year end. Q1-Q3 calls keep the round-4 filing-quarter default. This returns SBILIFE's APE 221.1/242.7 bn and the 21.4% market share to FY26 (they were Q4FY26 in round 4) while AUM 4.9 trillion stays Q4FY26. Rebuilt copies: aurobindo five rows unchanged from round 4, pilot10 104 group guidance rows -> 102 (the two are true subsidiary targets: Bajaj Housing and the Novelis Inc. release's 1.9-2.2 bn USD capex), so 0 true group targets lost; `kpi_series` 75 period changes of 6,185 keys = 1.2% (56 added, 6 removed; touched 137 = 2.2%). The stale T-081 test that kept a previous sentence's year is renamed `test_a_year_phrase_in_a_previous_sentence_is_not_this_figures_span`. Review `.tmp/T-192_DIFF.md`; live stores not rebuilt.
- **T-202 (12 Nov 2026): one schema version, numbered migrations.** Every pilot3 store carries `schema_meta.schema_version`; `reality_engine/pilot3/schema.py` holds `MIGRATIONS` (9 additive steps: `share_capital.count_basis`; `guidance.entity`/`entity_unsure`; the `event` table; the preferred windows + `fin_quarter_current`; the transcript tables/columns/views; the `kpi_series` confidence columns; `row_check.definition`; every index and view on the tables a store holds; T-197's `event.doc_type`/`title`/`body_excerpt`) and `migrate(conn)` is the one function that changes a store. `build.py` migrates once at the start of every `build --part`; the parts' scattered `ensure_columns` / `ensure` calls are gone (`ensure_columns` survives inside migrations only), so `build --part ratios` on an older copy no longer crashes on `count_basis`. CLI: `python -m reality_engine.pilot3.schema --db <copy> --status|--migrate` prints the version and pending steps. Read-only lookups never migrate: `lookups_pilot3.store_version()` (cached per routed store path, T-203) answers `_has_column` on a migrated store, a version-0 store is still probed exactly as before, and every reply's `provenance.schema_version` names the store, with a `schema_note` when it is older than the server. `transcripts._entities_in` sorts its entity list, so two builds of the same store write the same `entities` order. Rolled out on copies of pilot10/aurobindo/u8: 0 -> 9, every table's row count unchanged, second run a no-op; tests `reality_engine/tests/test_pilot3_schema_version.py` (7, incl. a v8 store gaining the T-197 event columns).
- **Ratio periods (T-107, 8 Nov 2026).** A ratio row (`kpi._RATIO_METRICS`: `roe_pct`, `roa_pct`, `nim_pct`, `cost_of_funds_pct`, `credit_cost_bps`, `ebitda_margin_pct`, `gross_margin`, `contribution_margin`, `adjusted_ebitda_margin_of_gov`, `opex_ratio`, `commission_ratio`, `pat_margin_pct`) takes the period its page prints, not the document's year by default: on a quarterly document a ratio that names no period of its own is the quarter's annualised rate (`sentence_rows(..., ratio_quarter=True)`, set by `extract_company` for every document that is not an annual report and is at most 80 pages), a year named beside the label ("for FY2026", "for the year ended 31 March 2026", "full year": `kpi._year_named`, whose scan stops at the label's line so a table header's bare "FY26" does not count) keeps the year, and a table's column header decides each column as before. The quarter is taken only when `keep_period` allows it, so a stale `FY27` default keeps its label instead of becoming a future Q4FY27 and being dropped; an insurer's ROEV and VNB margin are out of the set (a roll-forward over the year: SBILIFE's 19.7% ROEV is FY26). Cause: BAJFINANCE's Q4 FY26 build stored the highlights table's "ROE 20.0%" (its Q4 FY26 column) as FY26, so "ROE for FY26" answered the quarter's rate instead of the year's 18.1%. Measured on `t113_p10_v2.db` copies: BAJFINANCE `roe_pct` FY26 36 -> 28, Q4FY26 11 -> 19; the ten-company KPI build moves 22 FY rows to Q and loses none (ROE 8, credit cost 8, EBITDA margin 4, ROA 1, cost of funds 1), and `pilot3_ratio` / `pilot3_kpi` answer FY26 ROE 18.1 first (`pilot3_ratio` now serves `stated + derived`, the company's figure before the computed one). Cases in `tests/test_pilot3_kpi_ratio_period.py` (5).
- **Periods (T-049, 4 Nov 2026).** A period printed between the label and its value ("GNPA and Net NPA as of 30 September 2025 stood at 1.24%") is used instead of the document period, so that row is Q2FY26 not FY26; a quarter a later deck reprints for comparison keeps its own period and takes the later document's `known_at`. A prose line laid under a distant table header is not a table row (it used to take that header's column, e.g. Q4FY20 for "as of 31 March 2021"): any row label with a verb (stood, was, grew, compared, against …) is skipped by the table rule, and a value must be a whole token, so "2W" and "B2C" are not read as numbers. A ratio or stock figure dated 31 March (GNPA at "31 March 2025", AUM at "31 Mar 2026") is also stored under its Q4 label (Q4FY25, Q4FY26) beside the fiscal year: the quarter end is the year end, and the quarterly trend question was missing Q4; a flow (revenue, PAT) stays annual only. **A period can never begin after its document was filed** (`kpi.keep_period`, `kpi.period_start`): a row whose fiscal period starts after the document's `known_at` is dropped and counted as `period_after_doc`. The 4 Nov grade found 2019-era filings labelled Q1 FY27 because `June 26, 2019` was read as "June 2026" — the `MON_Y` pattern took the day for a two-digit year (now refused when a four-digit year follows: "June 26, 2019" is no period at all), and the misread date then became the document's default period. A transcript's `known_at` is raised to its call date (O1) before that test, so a call's own rows survive it.
- **Sector lexicon families (loop 3, 4 Nov 2026).** A lexicon file may declare `sectors: [bank, nbfc, ...]`: in a `--profile` build an entry of that file applies only to companies whose profile `sector` is one of them, so an IT company no longer gets `deposits` or `crar_pct` rows; without a profile only the families marked `no_profile: true` (`lenders`, `metals`, `orders`) apply, which keeps the pilot3 three exactly as they were. One file per sector: `bank`, `insurance_life`, `it_services`, `pharma`, `fmcg`, `auto_oem`, `consumer_internet`. An entry may also give `strict` labels (a list of regexes): `sentence_rows` uses them in place of `labels` when present and they require the value right after the term (e.g. `underlying volume growth\b[^.]{0,25}?(?=\d+(?:\.\d+)?\s*%)`), while the table/mix rules keep `labels` — this is how a deck's chart page ("Volume Growth Topline 23.7% Margin …") stops reading a neighbouring KPI's number. Gap quantifiers in a strict label are lazy (`{0,25}?`), never greedy, or the lookahead lands inside a later number. `value_unit` refuses a `$ bn` value for a `usd_mn` metric (the row would store 4,800 where its quote says "4.8 billion") and `finalize_unit` keeps `inr_bn` / `inr_mn` values with their printed scale. A results table's bare dates are relabelled by `relabel_group_columns` from the "Quarter ended | Half Year ended | Year ended" headings above them (30.09.2026 under "Half Year ended" is `H1FY27`), and `page_money_unit` reads a page's "(₹ in billion)" declaration. Measured on the pilot10 copy (`D:\RealityEngine\pilot10\scratch\w_kpi3.db`): A1 651 → 676 of 898, A3 99.85 %, A4 `xbrl_disagreements` 312 vs base 335, `test_pilot3_kpi.py` 45 passed, checkpages 145 (KEC 29, BAJFINANCE 59, HINDALCO 57).
- **KPI fix round (loop 3, T-056, 4-5 Nov 2026).** The sector gate had also deleted rows that are universal: `ebitda` and `roe_pct` moved to `common.yaml` (all sectors), insurer `aum` was added to `insurance_life.yaml`, and `ebitda_margin_pct` keeps its bare `margin` label in `metals.yaml` (metals neg `ebitda`) while `common` keeps the anchored entry. Table rows under a profile now take a column's period from its own header only: `_relabel_columns` assigns each quarter/half-year/year heading a contiguous run of columns centred under it, forced by the column's own date (a half year ends only Sep/Mar, a year only Mar) and by the repetition that starts the year-to-date block (Q2FY27 and H1FY27 both end 30.09.2026; a 31.03.2026 column under "Quarter ended" becomes `Q4FY26`, not `FY26`), and only the first quarter column of a results table is kept. A table value must be a whole printed token (`_whole_printed`: `791.0` inside `7,791.02` is refused; `_comma_decimal`: `0,37` is a decimal comma), a pct at most `max_pct` (100 unless the entry sets it), a day count at least 1, never a signed/negative count-money token, and a row that prints more values than the table has columns is dropped (`st["column_mismatch"]`); `keep_period` also drops rows whose period ends before `profile.window_start()` minus one year (`st["period_before_window"]`), dropping 278 deck-history rows (FY23-FY25 charts). `_unit_from_label` takes a pct only from a label that prints `%` (the "R&D expenditure 23,676" rupees are no longer a percent), and a bare rupee figure on a page that declares its unit keeps it (`page_money_unit` now reads "( in billion)" too, the ₹ glyph often lost: SBILIFE's GWP 1,012.9 is `inr_bn`). The sentence reader refuses a value whose label is on another line with another lexicon label between them (INFY's fact-sheet blocks), reads `from X to Y` as Y and `by N … to/at M` as M (a `by` figure is a change: ETERNAL's 18,288 not 316), refuses `impacted by` / `is an $18 million` / `larger than $50 mn` / `$50 mn plus clients`, and never stores the token after "compared to" as a second period (INFY DSO 67, not 69). Naming: `ebitda`/`roe_pct`/`aum` rows come back for KEC, SUNPHARMA and SBILIFE; the KEC `ebitda` Q2FY27 row is 271 crore ("EBITDA: Rs. 271"). No company names are in the code or the lexicons. Measured on the pilot10 copy: A1 677 of 898 (no company below its baseline; BAJFINANCE 71, ETERNAL 68, HDFCBANK 75, HINDALCO 69, HINDUNILVR 74, INFY 65, KEC 51, MARUTI 61, SBILIFE 75, SUNPHARMA 68), `test_pilot3_kpi.py` 53 passed, checkpages 145 (KEC 29, BAJFINANCE 59, HINDALCO 57) unchanged. The seed-20261105 hand read of 20 new rows per family is still short of 18/20 in most families (a deck's "Sales Volume" row was read as `revenue` until the `volume` neg was added after the read; HDFCBANK `advances` takes a rupee-scale table figure as crore; ETERNAL reads guided/call margins; KEC's `debt equity ratio` sits under `net_debt_to_equity`), so a second label fix round is owed.
- **KPI precision round 2 (loop 3, T-056, 5 Nov 2026).** Five general rules, every one `--profile` only, so pilot3's checkpages rows do not move. (1) After a company's rows are written, `_review_outliers` drops a row above 500x or below 1/500 of its (symbol, metric, unit) group median (groups of 4+; the factor was tuned from 25 because 25 dropped KEC's true `net debt including acceptances` 6,722 crore against a median polluted by small subsidiary figures) and any `pct` row above its entry's `max_pct`, writing symbol, metric, value, unit, quote, doc_key, page and reason to `<out stem>_kpi_review.csv`; `xbrl_segment` rows are never reviewed. Outlier groups on the pilot10 copy fall 28 -> 10 and every named absurd row (HDFCBANK advances 29,371,662,693, deposits 2,044,953, pat 746,712,933; BAJFINANCE gnpa 546,944; SUNPHARMA us_generics 582,201 `usd_mn`; HINDALCO net_debt_to_ebitda 103,515; SBILIFE revenue 24,416,322) is gone. (2) In an annual report, or any document over 80 pages, the document headline is no default period: `sentence_default_v1` takes a period only from the page's own first lines (`doc_default_period([page_text])`), else no row (`st["no_period_long_doc"]`); this removes SUNPHARMA's full-year US sales under Q1FY27. (3) A table row's label owns its value: `_label_owns_value` refuses a value when any word other than a unit, a period token or the entry's own alias sits between the row's label and it (HDFCBANK's side-by-side `Advances | ... | Fixed assets | ...` blocks), and a sector-family row must print a word of its own label in the quote (`_quote_names_label`; common `revenue` keeps label-on-the-line-above rows). (4) The sentence reader under a profile refuses a value led by `driven by`/`due to`, a prior-year clause ("last year we were at"), a fact-sheet column (a blank line or more than two line breaks between label and value), a figure after the label's sentence ends, a range band ("0.9%-1.5%") and forward/threshold wording (`target`, `range of`, `will`, `expected`, `minimum`); `advances` neg gains `capital assets`, `deposits` gains component/trust wording, `crar_pct`/`tier1_pct` gain Tier I+II and Car Finance, `esop_cost` gains director/remuneration. (5) `trillion`/`tn` is a unit (SBILIFE's 5.12 trillion AuM is 512,000 crore), a rupee token never fills a `usd_*` metric (the 582,201 mn "Gross sales" row is gone), and gross `debt[- ]equity` split out of `net_debt_to_equity` into `debt_to_equity`. Measured on `w_kpi5.db` (ten companies, fresh copy of `l3_base.db`): A1 674/898, with BAJFINANCE 70 (baseline 71) and HINDALCO 67 (baseline 69) the only companies below baseline (ETERNAL 68/65, HDFCBANK 75/71, HINDUNILVR 74/71, INFY 65/65, KEC 51/51, MARUTI 61/59, SBILIFE 75/67, SUNPHARMA 68/62); review rows KEC 0, BAJFINANCE 62, HINDALCO 42, HDFCBANK 9, SBILIFE 13, INFY 7, SUNPHARMA 10, MARUTI 13, HINDUNILVR 4, ETERNAL 0; `test_pilot3_kpi.py` 53 passed, `test_pilot3_core.py -m "not slow"` 29 passed, checkpages 314 checked / 145 found (KEC 29, BAJFINANCE 59, HINDALCO 57). The seed-20261109 hand read (20 new rows per company) counts KEC 16, BAJFINANCE 14, HINDALCO 15, HDFCBANK 14, SBILIFE 17, INFY 19, SUNPHARMA 20, MARUTI 15, HINDUNILVR 18, ETERNAL 15 right; the remaining wrong classes are a monthly export/volume figure under a quarter default, a segment/peer-band figure under a total metric, and duplicate periods from one printed row.
- **KPI precision round 3 (T-061, 4 Nov 2026).** Six general rules, no company named. (1) A number the text layer split in two is one number: `_row_string` joins `21` + `,213.89`, `find_values` reads `0. 77%` as 0.77 and refuses `77k`, and a money token printed with a three-digit dot group (`1.953 crore`) is the OCR of 1,953 crore. (2) Units: `lakh` is its own unit (`inr_lakh` = /100 crore, `count_lakh` = x1e5: HINDUNILVR's `2 lakh` direct reach is 200,000), and a bare count keeps `count` unless its own label prints million/lakh/crore (`13.77` under `Loans booked (No. in million)` is count_mn; `approximately 399,000` stays count). (3) Table alignment: values are right-aligned inside their cells, so `_assign_columns` takes the first value's offset as the row's alignment and, when the row prints one value per column, pairs them in printed order (KEC's `0.90` is H1FY26 and `1.00` H1FY27); values are assigned against the full column set and the kept quarter column is chosen after (`_kept_columns`), and a row whose label prints its own period (`FY26 Order intake of 25,280`) keeps it. (4) Subject: `_quote_owns_value` refuses a table quote that crosses another label (`Advances | ... | Fixed assets | 14,645.26`), `_neg_context` keeps a neg word to the label's line (the `%` above `Alumina Production` is not its neg) while still reading `order book \nand L1`, and `_belongs_to_next_label`, `_PAT_OCI` and `_CONSIDERED` refuse a fact-sheet number that is the next label's, PAT+OCI, and an investee's `considered in` figure. (5) Sentence guards apply in every build: plans and ceilings (`another`, `planned`, `up to`, cumulative), a share of another base (`70% of the approved thresholds`), a numbered list/section marker (`4. In Q4`) and a lakh-crore aggregate (`17.15 lakh Cr`); a period after `as against`/`compared to`/`lower than` belongs to the comparative, not to the value. (6) The outlier gate is 100x (median of absolute values, so BAJFINANCE's `nnpa_pct` 77 against a 0.4% group is dropped and KEC's true 6,722 crore net debt kept), and a page that is a monthly sales release or an investee statement (Form AOC-1, `Independent Auditor's Report`) contributes no KPI rows. Measured on `D:\RealityEngine\pilot10\scratch\w_kpi6.db` (fresh copy of `combined2.db`): A1 727/898 — BAJFINANCE 77, ETERNAL 67, HDFCBANK 80, HINDALCO 75, HINDUNILVR 77, INFY 66, KEC 64, MARUTI 76, SBILIFE 74, SUNPHARMA 71; KEC (64 vs 66) and HINDALCO (75 vs 76) finish below their baseline because the new period rules re-dated rows the baseline had counted. The seed-20261111 hand read of 20 rows per company (new rows first, all rows where fewer than 20 are new) scored KEC 18, BAJFINANCE 17, HINDALCO 12, HDFCBANK 16, SBILIFE 16, INFY 5, SUNPHARMA 14, MARUTI 15, HINDUNILVR 12, ETERNAL 16 of 20: only KEC meets 18/20, so the round fails its precision target. Remaining families: an unlabelled segment table's revenue rows (INFY), a gross/net-debt table read as `net_debt_to_ebitda` (HINDALCO), flow changes (`↑₹0.78 tn`) and segment figures stored as total levels, and a segment percentage stored as the company margin (HINDUNILVR 4%). `test_pilot3_kpi.py` 66 passed.
- **KPI three faults: segment totals, debt ratios, flow periods (T-064, 4 Nov 2026).** Three general rules, no company named. (1) Table shape: a row that prints more values of the entry's kind than the chosen header has columns is not that header's row (the `row_cand` count in `table_and_chart_rows`); a segment table that prints "Revenue" over nine business-segment columns under a two-date caption no longer gives the company's revenue. A block heading that joins the row string does not own the row's value: `_own_row_hits` keeps the metric whose label starts last ("Leverage Net Debt" is the net-debt row, not the leverage ratio), while overlapping aliases of one word ("Revenues" matches `^revenue` and `^revenues?`) keep every hit. (2) A flow over the year gets no Q4 twin: `_q4_twin` now twins only `_STOCK_METRICS` (balance-sheet levels and ratios: net debt, AUM, order book, deposits, GNPA/NNPA, CAR, CASA, DSO, working-capital days), so an FY26 ROE or EBITDA margin is not also Q4 (money flows such as PAT and loan-loss provisions are not stock levels either). (3) A direction word without a level link is a change, not a level: `_DIRECT_CHANGE` refuses "DSO is down 2 days" (2 is the change; 67 days is the level) while "reduced to 134 days" keeps the value; a shorter alias of one label is skipped under its longer form ("EBITDA as a %" under "EBITDA as a % of TO"), and `_belongs_to_next_label` strips the newline before the next label so a dashboard's "EBITDA as a % of TO / 4 %" stores no neighbouring growth figure as the margin. (4) A number glued to a known unit is one value: `find_values`/`_value_matches` accept "4.5x" and "25kt" (the suffix is the unit) while "2W" and "77k" stay refused; this restores the ratio sentences the whole-token guard had started to drop. Five new cases in `test_pilot3_kpi.py`.
- **KPI branch line: period qualifiers and a hedge (T-066, 5 Nov 2026).** Two general rules, no company named, `kpi.py` only. (1) "YTD" / "year to date" / "till date" / "to date" are period qualifiers, not plan words: they say which period a value belongs to (a first quarter's YTD intake is that quarter's intake, and an order book is a stock), so they left `_PLAN_LEAD` and a value printed with one is stored; `_ytd_period` then dates a YTD *flow* to the period its document reports (Q2 -> H1FY, Q3 -> 9MFY, Q4 -> FY, Q1 unchanged) while `_STOCK_METRICS` keep their date, so "YTD order intake of Rs. 16,050 crore" in a Q2 release is H1FY26 and "YTD Order Book of Rs. 39,325 crore" stays Q2FY26; T-073 adds the filing-date rule: when the document was filed after the quarter ended and its own sentence names no period, the flow is year-to-date **as of the filing date** (`fiscal_period='YTD'`, `as_of_date` = filing day), so a later release's "YTD order intake" cannot overstate the half, while an explicit half-year phrase keeps H1. (2) "would" is a hedge on a level the management states ("the EBITDA per ton ... would be north of $1,000"), not a plan, so it left `_FORWARD`, while "will" still marks a commitment ("capex will be INR2,000 crore"). Restores KEC's order intake 6,303/6,300 (Q1FY27) and order book 36,267 (FY26/Q4FY26) and 39,325 (Q2FY26), and HINDALCO's EBITDA per tonne 1,000 USD; `checkpages run` 145 (KEC 29, BAJFINANCE 59, HINDALCO 57) with 13 rows added on the 314 checked pages and none removed, `test_pilot3_kpi.py` 72 passed, A1 728/898 on `w_kpi8.db` (KEC 64, HINDALCO 75).
- **KPI goal-brief round (T-079, 5 Nov 2026).** One round run from the goal (18 of 20 hand-read rows right for INFY and HINDALCO, no company two rows worse) with no edit list; every rule is general, no company name in code. On a `sqlite3` backup of `pilot10.db` (`D:\RealityEngine\pilot10\scratch\w_t079.db`) all ten companies were rebuilt once (`--part kpi`, 228 s). (1) Unit: a table's own caption states its currency — `_usd_unit` reads "In US$ million" / "(Dollars in millions)" at or within 150 px above a row, so INFY's US$ statements are `usd_mn` while the rupee statement above them stays crore. (2) A contractual commitment is not capex ("... contractual commitments for capital expenditure of $141 million"), and a value followed by "arising from / pertaining to" is a component, not the total. (3) An auditor's "Other Matter" paragraph (branches, subsidiaries, joint ventures, a trust), a "share of ... associates and joint ventures" figure and a comparative label ("compared to a net income of $110 million") are not the company's; `_SENT_END` no longer cuts a sentence at "Rs."/"No."/"Ltd.". (4) "For the first nine months" / "six months ended 30 Sep 2025" date the figure's own span (`_frame_period`: 9M/H1 of the stated fiscal year). (5) Periods: "Third Quarter Fiscal Year 2026", "Quarter 4 (January-March), FY2025-26" and "Q2 (July-September), FY 2026-27" are quarters; OCR "04 FV26" is Q4FY26; a bare "Q4" right after a value is the document's fiscal year; "as of 31 Mar 2026 and 31 Mar 2025 was V and V" pairs the first value with the first date; a group heading on the results header row itself ("3 months ended | Year ended", digits included) relabels its own columns, and a single heading covers every column. (6) A bare year token ("Particulars 2026") and a footnote marker "(3)" are never money levels; "by" plus an OCR rupee glyph ("AUM grew by z 20,811") is a change, not the level; a TTM row is not a quarter's, and a table's own "EBITDA" row wins over its "Business Segment EBITDA" sum. (7) Entity: a page titled by a subsidiary's release ("Novelis Reports ...") sets `basis`, and a nearby "<Name> Limited" that is not the reporting company's own name sets the dimension; the company's own title is skipped by symbol and profile name. Measured: `checkpages run` 145 (KEC 29 / BAJFINANCE 59 / HINDALCO 57); A1 759/898 with every company exactly at the live level (BAJFINANCE 79, ETERNAL 72, HDFCBANK 84, HINDALCO 77, HINDUNILVR 81, INFY 72, KEC 64, MARUTI 81, SBILIFE 76, SUNPHARMA 73); `test_pilot3_kpi.py` 79 passed. Hand read on the copy: before (seed 20261105) 124 of 200 — KEC 13, BAJFINANCE 16, HINDALCO 9, HDFCBANK 14, SBILIFE 16, INFY 7, SUNPHARMA 15, MARUTI 13, HINDUNILVR 15, ETERNAL 6; after (seed 20261109) 134 of 200 — KEC 14, BAJFINANCE 12, HINDALCO 13, HDFCBANK 11, SBILIFE 17, INFY 18, SUNPHARMA 12, MARUTI 18, HINDUNILVR 16, ETERNAL 3. INFY reaches 18/20; HINDALCO does not, and BAJFINANCE (-4), HDFCBANK (-3), SUNPHARMA (-3) and ETERNAL (-3) fall behind their before read. Rows that stop the target: BAJFINANCE's BFSL/BHFL/Bajaj Broking slides (an abbreviated subsidiary name is not a "<Name> Limited"), HDFCBANK's CASA column periods and HDBFSL/industry figures, SUNPHARMA's net-cash sign and a subsidiary's revenue, ETERNAL's acquisition cash stored as net debt, a spend stored as a count and segment margins, HINDALCO's "Adjusted free cash flow before capex" stored as capex and segment-table dimensions. A self-inflicted regression is named here: a "Statutory Reports" section heading makes `page_basis` return "statutory" on 8 sampled rows across HDFCBANK, SUNPHARMA, MARUTI and ETERNAL; the fix is a stoplist of report-section words in that title rule, left for the next round. Evidence: `.tmp/kpi_before.tsv`, `.tmp/kpi_after.tsv` (row, quote, verdict, why).
- **KPI goal-brief round 2 (T-079, 5 Nov 2026).** The four regressions of round 1 were the classes below, not noise. `page_basis` now requires a release title to carry a release phrase after the verb ("<entity> Reports <quarter|financial|results|press|earnings>"), so a "Statutory Reports" section heading is no longer an issuer; the entity words (BFL/BHFL/BFSL/HDBFSL/Bajaj Broking) moved out of `kpi.py` into the new `lexicon/page_entities.yaml`, and "Q3 FY26 Executive summary - BFSL" / "Bajaj Broking's performance highlights" name the reporting entity. "Net cash of $3.2 bn" is stored as negative `net_debt` (a transaction's "net cash acquired on acquisition" is still refused), "adjusted free cash flow before capex" is not capex, a mix table's title needs a mix word (`by|wise|mix|split|composition`), a value followed by "Market Capitalisation" is not the metric, a title "quarter ended 31 March" makes the document default Q4 rather than FY, a short line of >=3 numbers is a table row not a sentence, and a percentage whose 300-char window names two or more segments is the group's margin (one segment: that segment's). On `w_t079.db` (one build, 238 s): `checkpages run` 145 (29/59/57), A1 759/898 with every company exactly at live, `test_pilot3_kpi.py` 82 passed. Same-seed read (seed 20261105, the rows still present; removed rows counted separately): KEC 13 right (5 wrong removed), BAJFINANCE 18 (0), HINDALCO 10 (3 wrong + 2 right removed), HDFCBANK 14, SBILIFE 16, INFY 12 (7 wrong + 1 right removed), SUNPHARMA 16, MARUTI 13 (2 wrong removed), HINDUNILVR 16, ETERNAL 10 (4 wrong removed) — 21 wrong and 3 right rows removed, no company below its before read. Fresh-seed read (20261111): KEC 17, BAJFINANCE 16, HINDALCO 15, HDFCBANK 15, SBILIFE 14, INFY 17, SUNPHARMA 16, MARUTI 16, HINDUNILVR 19, ETERNAL 15. HINDALCO still does not reach 18 and MARUTI is one short of 17; the stopping rows are listed in the blueprint. Evidence: `.tmp/kpi_same_seed.tsv` / `.tmp/kpi_same_seed_judged.tsv` and `.tmp/kpi_fresh.tsv`.
- **KPI goal-brief round 3: eight regressions of the branch (T-079, 5 Nov 2026).** One rule round on a fresh `sqlite3` backup (`D:\RealityEngine\pilot10\scratch\w_t079b.db`, all ten companies built once), no company name in code. `kpi.py` + `lexicon/consumer_internet.yaml` + `test_pilot3_kpi.py`. (1) Abbreviations are whole words: `_ABBREV` uses `(?<!\bRs)`-style lookbehinds, so a plurals' "rs"/"no"/"co" no longer hides a sentence end ("quarters. Vimal", "factors. The Company") while "Rs. 1,436 crore. Next" still splits only after crore; `_sentence_bounds` now runs `_SENT_END.finditer(text)` and stops at the first match at/after `pos`, because `finditer(text, 0, pos)` could not see the capital at `pos` for its lookahead. (2) A bullet mark at a line start (`_BULLET_MARK`, `•✓▪►`) is a sentence boundary, so a segment word in another bullet cannot label a figure; when the bullet sentence names no segment, `_block_heading_dim` reads the block's own heading (the trailing heading when the bullet is the block's last line, else the nearest heading above it, with `\d+.` numbering stripped), and an entity page's overview bullets stay the entity's (their dim is `total`, then `page_basis`). (3) `_entity_before` only accepts the paragraph's subject: a `Limited` name followed by its predicate (`is|are|has|in which|reported|...`) or a block-heading quarter, searched within the blank-line paragraph and 600 chars before the label, nearest first; an address block or a passing mention ("stake sale in subsidiary HDB Financial Services Ltd, Other Income grew") no longer gives an entity. The abbreviated-name fallback (`page_entities.yaml`: BHFL/BFSL/HDBFSL/BFL) is unchanged. (4) `page_basis`' one-word-quarter title ("<word> Q3FY26") needs an earnings/results/presentation/call word after the quarter and refuses a section word from `_SECTION_WORDS` (metrics, "results", "highlights", "snapshot", "company", ...), so "Novelis Q3FY26 Earnings" is `novelis` while "Revenue Q3 FY26", "Highlights Q2FY26", "Results Q2 FY26" and "Company Q2 FY27 Earnings Conference Call" are not issuers. (5) `VAL_RX` starts only at a token boundary (`(?<![A-Za-z0-9])`), so "A320 deliveries", "B737 orders" and "A32071" yield no number and 1,200 / INR2,000 / 21,213.89 stay whole. (6) `_FRAME`'s `H1` is refused when a comma or digit follows it: "Net Revenues: H1,91,218.60 crore" is the OCR of the rupee sign, so HDFCBANK p83 NNPA 0.38 and ROA 1.94 (and CAR 19.7, ROE 14.3) are FY26, not H1FY26. (7) `_PROSE_ROW` includes is/are/has/have/had, so the short-line table guard keeps prose: SBILIFE's "APE channel mix for 9M FY 26 is bancassurance channel 62%, agency channel 27% & other channels 11%" is a sentence again (banca 62 9MFY26, 53 H1FY27, 47 Q1FY27, 60 FY26). (8) `segment_revenue_rows` stops its heading search at a blank line, so a bullet block's heading cannot be the next section's title; `consumer_internet.yaml` gains "adjusted revenue" as a strict sentence label, so ETERNAL's "At a consolidated level, Adjusted Revenue grew ... to INR 16,692 crore" is a sentence row (`total`, Q3FY26) and 17,680 FY26 is `total` too (the Q1/Q2 letters add 20,648 and 24,621). Measured on `w_t079b.db`: `test_pilot3_kpi.py` **90 passed** (eight new real-text cases), `checkpages run` **145** (KEC 29 / BAJFINANCE 59 / HINDALCO 57), A1 **759/898**, every company exactly at live; row counts 2,070→2,065 BAJFINANCE, 189→192 ETERNAL, 671→672 HDFCBANK, 709→710 HINDALCO, 572→566 KEC, 703→707 SBILIFE (others unchanged). Collateral reported in the blueprint: the BAJFINANCE strategy page's MFI/2-Wheeler AUM 2,317/6,220 are `total`, nine wrong `mortgage` BAJ rows are `bhfl`/`total`, HDFCBANK's OCR "HOB Financial Services Limited" rows read `hob_financial_services`, and eight HINDALCO Novelis rows whose segment word was in another sentence are `total`. No new `typecheck` errors.
- **KPI wrong-class round (T-081, 5 Nov 2026).** One rule round on the six classes Opus read on `w_t079b.db`, one 10-company KPI build on a `sqlite3` backup (`D:\RealityEngine\pilot10\scratch\w_t081.db`), every rule general and no company name in code; company words stay in `lexicon/`. (1) Sign: `_NEG_LEVEL` stores "was a loss of $160 million" and "net debt is minus INR6,000 crores" negative. (2) Entity: `_entity_before` reads the nearest legal-name heading before or after the paragraph (an annual-report box prints the investee heading after its text; an all-caps address line followed by a street is not one, `_entity_heading`), and `lexicon/page_entities.yaml` names the entities a heading prints ("Subsidiaries – Q2FY27 update – HDB Financial Services") or a sentence starts with ("HDFC ERGO has ..."); a document that names an entity on its first pages passes that basis to its continuation pages (`doc_basis`). `find_dimension` reads the segment that opens the block ("Hyperpure - Revenue grew", "Novelis recorded shipments") inside the figure's paragraph, and a deck bullet may look further back for a heading-only line ("Novelis*"); a line naming two or more segments is a legend, not a subject; a margin's two-segment rule reads its own paragraph; a table's page caption ("Hindalco (India) Business : Key Financials") names the business the table reports. (3) Period: a period before the label counts only inside the label's sentence; a quarterly cue ("quarterly", "QoQ", "previous quarter", a line-start "March Quarter" or "Quarter 4" heading) dates a year-to-date flow to its closing quarter (H1->Q2, 9M->Q3, FY->Q4); "improved to X from Y in Q3" dates X to the quarter after the comparative; a two-column "A v/s B" table pairs the nth label occurrence with the nth pair; "During FY 2025-26" frames the sentences that follow; an ascending chart axis (FY24-25 / FY25-26) takes the later year. (4) Revenue: `sales of investments`, `sales promotion`, `revenue from sale of goods/services` are not revenue; a table row whose matched label belongs to the neighbouring table on the same text line is refused by the quote-at-the-row guard (`_quote_has_metric`), and a bare "Revenue" row under an R&D caption is refused. (5) An analyst's question ("take back market share to 50%?") is not a KPI; "Capex per store" is not capex; a count in a use-of-proceeds/prospectus table is not stores; "cumulative ... crossed 50,000 units" is a milestone; a bare count printed with decimals is an amount. (6) `_INVESTEE` matches the investee phrase across a slash ("financial statements/ financial results of eight subsidiaries"). Lexicon: `common.yaml`, `lenders.yaml`, `bank.yaml` (book value per share unit `inr`), `dimensions.yaml` (India Business), `page_entities.yaml`, `auto_oem.yaml` (network inventory). Results: `test_pilot3_kpi.py` 97 passed, `checkpages run` 146 found (KEC 29 / BAJFINANCE 59 / HINDALCO 58), A1 759/898 (BAJFINANCE 78 against its live 79; the other nine at or above). The rows of the ticket and the rows these rules move or drop are in the T-081 blueprint bullet.
- **Quote scale reconciliation (T-242, 26 Nov 2026).** `kpi.reconcile_quote_scale` checks every scale-unit row (`inr_*`, `usd_*`, `count_*`; percentages/ratios/days/volumes untouched) before `kpi_series` write: when the quote prints a number `N` with a unit word (`crore/cr`, `lakh`, `million/mn`, `billion/bn`) and `value * unit_factor` differs from `N * quote_factor` by >1% while matching after `10^k` (`k in 1..3`), an unambiguous quote repairs `value/unit/scale` to the quote's printed amount (and `table_and_chart_rows` passes the full token `m.group(0)` to `_page_unit_canon` so an explicit unit suffix is never overridden by a page declaration), whereas an ambiguous quote keeps the row and marks it `unverified` in `row_check` / `row_check_fail` with `scale_mismatch: quote prints <N unit>`; matching rows are never modified. Tests: `test_pilot3_kpi.py`.
- **T-164 measured (round 8, 11 Nov 2026).** u8: 24,835 statements, 'other' 30.9-36.5% per company; q12: 43,007
  statements, 'other' 27.8-42.3%. Added rows vs the round-7 baseline are management statements only (u8 +1,043,
  q12 +3,775; the nine reviewed calls contribute BEL +366/+233, SAIL +261/+187, EDELWEISS +276, KIMS +137,
  TATACONSUM +62, each management). Speaker rules: an IR/moderator title is never promoted to management and IR
  lines are not stored (481 baseline IR script rows removed); a DOI block whose heading is alone on its line is
  read and its names keep the block role (ANANDRATHI "Anand Rathi", TATACONSUM "L Krishnakumar"); an initial-led
  label ("G Vivek:", "S Ranganathan:") starts that speaker's turn, so EDELWEISS analyst questions are no longer
  the chairman's words (solvency question: 1 row in `transcript_question`, 0 statements) and BEL has 0 Manoj
  questions. Management statements lost vs baseline: 15 rows, every one carried another speaker's label inside
  it (CIPLA analyst questions, IDEA/EDELWEISS reattributions); each is a question now or stored under its own
  speaker. Entities: the longest printed span wins (Capital Foods, Tata Copper Plus, SG Mart); single tokens
  inside a longer printed name and generic capability phrases (Communication Suite, Navigation Complex System,
  Electronic Warfare Suite, Youngest Aircraft Fleet) are out; GNPA/GMV/TAM/RCC/WHRS and learned all-caps metric
  words (figure beside the token in 2+ calls and in >=half its uses) are out; the call's own
  "<Name> Pvt Limited (X)" expansion makes X a company (SBPL). `whole_turn` is keyed on (doc_key, answer_turn)
  and expands prepared remarks only when selected (SAIL safeguard limit=2: 32 rows over 2 turns). Seeds
  9264/10264 (50 entity-tagged and 40 topic-tagged statements per store): entity precision 93.7% (u8
  93.5/93.5, q12 98.4/89.6), topic label precision 97.3% (u8 91.8/98.6, q12 100/100); named-programme recall
  NGC 39/41, Virupaksha 2/2, Capital Foods 138/140, Tata Copper Plus 8/9, SG Mart 3/3. Artifacts
  `D:/RealityEngine/v2/review/t164_r8/r8_entity_<seed>.csv`, `r8_topic_<seed>.csv` (statement text + right/wrong per item). Code:
  `reality_engine/pilot3/transcripts.py`, `reality_engine/pilot3/lexicon/business_abbrev.txt` and
  `plugins/reality-data/server/lookups_pilot3.py`. Tests: transcripts 22, speakers 13, kpi 108 passed + 6 errors
  (the sandbox refuses pytest's tmp_path directory, WinError 5), no-company-literals 7, guidance 32,
  answer_check 25, doc_identity 21, profile 8, lookups_pilot3 35 + 1 skipped, lookups_docs 18.
- **T-194: the tool fixes for early stopping (12 Nov 2026).** T-189 graded four models on AUROPHARMA and
  "stopped early" was the top miss cause for all of them, so the tools, not the prompt, changed: (1) `pilot3_topic`
  (`lookups_pilot3.topic`, also `p3ask topic` and the MCP tool) returns everything on ONE theme in one call, grouped
  by document date -- statements verbatim from every call, the related guidance / KPI / page-cell / `event` rows --
  with `counts` matched/shown/cut and a one-line `text` saying it; the ask's words expand to the lexicon, so
  "USFDA inspection" also finds OAI, VAI, Form 483 and warning letters, and "launches" also finds gRevlimid. Replies
  stayed small at that version: 20 items with the group carrying the date/document/title and the item carrying only
  its own fields measured 6.8-15.8 kB over nine AUROPHARMA topics (`TOPIC_LIMIT` = 20); T-197 below adds the coverage
  block and page-text reach and caps every text reply at 20 kB by construction. (2) `pilot3_search` runs the exact phrase
  first (money normalised: "US$2 bn" = "$2 billion" = "2 billion"; the short printing "2 bn" ranks after the exact
  phrase) and always states "N page(s) match ... k shown" with `pages_matched`, `pages_short` and `pages_like`
  (the substring count, which is wider -- "2 billion" is inside "22 billion"), and the hits grouped by document.
  AUROPHARMA "2 billion": 25 phrase pages + 4 short, 34 by substring; the old OR search put Zentiva's "$4 billion"
  first. (3) `reality_engine/pilot3/lexicon/pharma.yaml` gained a `topics:` block (usfda_inspection, oai, vai,
  warning_letter, form_483, price_erosion, anda, launch, biosimilar, api_pli, specialty_injectables), gated by the
  file's `sectors: [pharma]`; `transcripts.load_topics(sector)` adds it, the extractor passes the profile sector per
  company, and `transcripts --retag` re-tags stored statements in place and reports the `other` share before/after
  (AUROPHARMA 38.5% -> 35.7%; pilot10 SUNPHARMA 33.1% -> 32.4% after the general vocabulary -- the 75.7% -> 33.1%
  fall on that 8 Nov store is the T-164 r6 general refresh, not this). (4) the new `event` table
  (`pilot3/events.py`, build part `events`) turns announcement titles and the first pages into one row per event:
  inspection (unit, start/end dates, outcome OAI/VAI/warning letter/Form 483/no observations/EIR/closed), buyback,
  merger, acquisition, dividend, each with doc_key+page, quote and `known_at` (AUROPHARMA: 91 events, 40
  inspections, 14 in FY26). (5) `as_of`: `topic` and `search` state the day and the matches they hid, and the
  `page` reader (`p3ask`) returns no row for a document first known after the day and says why (four T-189 answers
  looked ahead through `page`). Tests: `plugins/reality-data/tests/test_lookups_pilot3.py` 60 passed + 1 skipped,
  `reality_engine/tests/test_pilot3_events.py` 3, `reality_engine/tests/test_pilot3_lexicon.py` 3; blueprint
  section 2 (T-194 block).
- **T-197: discoverable tool replies -- one coverage block, paging, text reach, event bodies, cells values (12 Nov
  2026).** T-196's grader found 8 of 21 held answers missed because the reply LOOKED complete (a tagged count read as
  "everything management said") and 8 because the model stopped at the first hit. Every fix is a property of the reply
  shape or the search method, never a company or question literal. Code: `plugins/reality-data/server/lookups_pilot3.py`
  -- shared `_coverage` / `_documents_index` / `_scope_line` / `_hidden_documents` / `_window` / `_read_next` /
  `_shrink` helpers, `topic` + `statements` page-text reach (`_topic_plan` now carries the lexicon's plain words for
  an FTS seed), `cells` values, `docs`/`search`/`semantic` paging; `plugins/reality-data/server/lookups_semantic.py`
  (`offset`, coverage); `plugins/reality-data/server/server.py` (offset signatures, instructions rules a-e,
  descriptions); `reality_engine/scripts/p3ask.py` (help); `reality_engine/pilot3/events.py` + `schema.py`
  (`EVENT_ADDITIONS`: `doc_type`, `title`, `body_excerpt` from the cue sentences of the first two pages) and
  `reality_engine/pilot3/lexicon/{common,pharma,metals}.yaml` (`event_cues`; `event_amount_cues` demoted so a
  letterhead number never leads the excerpt). Every text reply (topic, statements, search, semantic, cells, docs)
  carries `coverage`: searched, not_searched (a source in exactly one of the two lists), matched_total, shown, cut,
  offset, documents (the matching documents; at most max(limit*3,10) by default -- `documents=all` lists every one,
  `documents_not_listed` counts the rest -- the rest summed by type and month), hidden_after_as_of (documents and
  dates, inside coverage only) and outside_date_filter; its `text` starts
  with the scope and the exact next call; replies are trimmed below 19 kB by a fixed cut order (`coverage.detail`
  says what was cut). Tests: `test_lookups_pilot3.py` 68 passed + 1 skipped (T197ReplyShapeTests: coverage keys and
  text on every text tool, page-text reach labelled `match: text`, offset paging across five tools, read_next,
  as_of hidden documents on nine tools, outside_date_filter, label-only cells carry `values`, every matching document
  named when items are cut), `test_pilot3_events.py` 6 (body/title/doc_type plus the additive migration),
  `test_p3ask.py` 7, `test_pilot3_no_company_literals.py` 7, `test_lookups_docs.py` 18. Measured on copies (checkpoint,
  copy, `PRAGMA journal_mode=DELETE`) of `pilot10.db` (KEC/HINDALCO/SBILIFE/INFY/MARUTI) and `aurobindo.db` with the
  12 lexicon themes order book, capex, margin guidance, dividends, buyback, regulator inspection, acquisition, credit
  rating, debt, launches, pricing, capacity: matched items 3,976 -> 16,759 and 2,413 -> 5,530, documents 251 -> 1,423
  and 90 -> 856, every doc type reached, max reply 19.1 kB, median topic call 0.27-0.34 s;
  `.tmp/T-197_MEASURE.md`; blueprint section 2 (T-197 block).
- **T-204: reply size and truthfulness of the coverage block (12 Nov 2026).** `_documents_index` lists at most
  `max(limit*3, 10)` documents (the rest summed and counted in `documents_not_listed`), every paging tool takes
  `documents='all'`, and `_reply` keeps `hidden_documents` inside `coverage` only. A source the store has no table for
  goes to `not_searched` only. `_trim_topic_reply` now sizes its byte budget to the page (`max(6 kB, 3 kB x limit)`,
  18 kB cap) and enforces it through `_shrink`'s new `cap=`, so a 2-item page is 5.9 kB (was 8.1 kB; 15 kB before
  T-204) and the detail note is counted in the cap. Tests: `test_lookups_pilot3.py` 72 passed + 1 skipped (T-204:
  10 of 60 theme documents at limit=2 under 6 kB, `documents=all` on topic/docs/search, a source in exactly one
  list) and `test_fetch_manifest_out.py` 3.
- **T-199: one resolved atom per printed figure (13 Nov 2026).** T-196 measured ~1,850 of 2,134 AUROPHARMA
  table/chart pages never read into figures. The pipeline is `page_reader export` -> a reader (a free model, or a
  Claude Code Haiku subagent session writing files) -> `page_reader --reader file:<DIR>` -> `pilot3.atoms`. Export
  writes `DIR/b<NNN>/<stem>.jpg` (long side at most 1,280 px) + `<stem>.prompt.txt` (exactly the `read_page` prompt)
  for every `table_or_chart`/`needs_ocr` page, 8 per batch, and dedupes identical page text by earliest `doc.known_at`
  into `duplicates.csv`; `--ocr-db` feeds the layout prompt exactly as `page_route` does. The file reader returns
  `b*/<stem>.reply.txt` (missing -> `status: error`, `error: no reply`), skips the second pass and stores `reader =
  haiku_sub`. `reality_engine/pilot3/atoms.py` (`--store`, `--duplicates`, build part `atoms` after `checks`) writes
  `page_atom` (migration v10 in `schema.py`) with the resolved `period` / `basis` / `unit` / `scale` / `value`, the
  label's `definition` and `check_status` (`verified` only when position-checked AND period+unit resolved; else
  `unverified` + `check_reasons`); the period reads a dated results header ("QUARTER ENDED (UNAUDITED) >
  30.09.2025" -> `q2fy26`, "AS AT 31.03.2025" -> `fy25` with `as_at`) and a row label that is a period before
  falling back to the document's, a growth column (`YoY`, `QoQ`, `Chg`, `▲`) is unit `change`, never a level, and
  two values for one row/period/basis in one document are both `same_doc_conflict`. Round 3 (13 Nov) writes a row's
  heading into `page_cell.row_label` as `<section> > <label>` when the label starts with a printed list marker or is
  printed on two lines (`parse_grid` carries the section; every other label keeps its old text), keeps equal values
  printed in two columns as two cells (`reference_geom.settle_page` claims each printed word; a claim that finds no
  other word stays a loose unverified cell), and reads the unit from the row's own label/header words before any page
  declaration (ratio/times -> `x`, days -> `days`, margin/%/share-of -> `pct`, count nouns -> `count` with
  `count_unit=<word>`; a `sr`/`s.no` label or a year printed as a value makes no atom; "2.5 million tonnes" is a
  count, never rupees). `pilot3_cells` serves the atoms
  (resolved fields, period filter on the resolved column) and falls back to `page_cell` only while the store has no
  atom rows; `pilot3_fact`/`pilot3_kpi` fall back to atoms (`source: page_atom`), never serving a change atom as the
  level nor an atom whose unit is not the family the metric's own definition carries (KPI lexicon / ratio formulas);
  `pilot3_topic` lists atoms. Files: `reality_engine/v2/page_reader.py`,
  `reality_engine/v2/{reference_pages,reference_geom,reference_vote}.py`, `reality_engine/pilot3/{atoms,schema,build}.py`,
  `plugins/reality-data/server/lookups_pilot3.py`; tests `test_v2_page_reader.py` 11, `test_pilot3_atoms.py` 32,
  `test_v2_reference_pages.py` 7, `test_v2_reference_geom.py` 11,
  `test_pilot3_schema_version.py` 8 (migration v10 twice idempotent), `test_lookups_pilot3.py` 82 + 1 skipped,
  `test_store_routing.py` 7, `test_pilot3_no_company_literals.py` 7. Blueprint section 2 (T-199 block).
- **T-203: one server, every store (12 Nov 2026).** A test company in its own store no longer needs an edit to
  `.mcp.json`: `REALITY_PILOT3_STORES` names a registry JSON (`D:/RealityEngine/stores.json` by default, generated
  by `python -m reality_engine.scripts.store_registry --scan D:/RealityEngine --out D:/RealityEngine/stores.json`),
  `resolve_symbol` -- the first call of every `pilot3_*` tool -- searches the registered stores in order and sets a
  `contextvars.ContextVar` the tool reads, and `connect()` keeps one read-only connection per path.
  `REALITY_PILOT3_DB` still pins one store (tests, A/B runs) and switches routing off. A symbol held in several
  stores is answered by the first one and `provenance` carries `store` plus `also_held_in`; a `not_pilot3` reply
  names every store searched; `pilot3_sql` takes `symbol=` / `store=` and, with neither, lists the registry;
  `catalog(db='pilot3')` lists it too and `schema(..., db='pilot3', store=...)` reads one store. The generator
  orders stores freshest build first, which is what the current code can read: the repo's own `pilot3.db`
  (4 Nov 2026) is the last fallback and cannot serve KEC through the T-192 code (`no such column: k.entity`).
  `core.connect_pilot3` opens a store whose WAL side files are gone `immutable=1`, but only after the normal
  `mode=ro` open fails and only when it has no non-empty `-wal`; a live WAL store is never read immutably.
  Files: `plugins/reality-data/server/{lookups_pilot3,core,server,catalog}.py`,
  `reality_engine/scripts/{store_registry,p3ask}.py`, `.mcp.json`; tests
  `plugins/reality-data/tests/test_store_routing.py` (7 passed) and the existing `test_lookups_pilot3.py`
  (60 passed + 1 skipped). Verified with no `--db`: `p3ask fact symbol=AUROPHARMA` (aurobindo.db),
  `KEC` (pilot10.db, `also_held_in` the default store) and `BHARTIARTL` (p20new.db), each provenance naming its
  own path.
- **KPI period round 4 (T-081c, 5 Nov 2026).** `reality_engine/pilot3/kpi.py` + `reality_engine/tests/test_pilot3_kpi.py`: one rule round on the two period classes Opus read on `pilot10.db` (a call figure dated to the year, a deck row dated to the comparison quarter), one 10-company KPI build on a `sqlite3` backup (`D:\RealityEngine\pilot10\scratch\w_t081c.db`, 6,054 rows against 6,042), no company name in code. (1) `_CMP_BPS` + `_bps_value_period`: a bps amount followed by a comparator link ("an improvement of 27 bps over Q1 FY26", "reduced 4 bps over Q3 FY26") makes that quarter the *comparative*; the value is the quarter after it (rolling into the next fiscal year at Q4), except a year-on-year comparative (same quarter, previous fiscal year: "up 27 bps over Q2 FY25" in a Q2FY26 deck), where it is the document's own quarter. The comparative no longer enters `cand`, and a fallback resolves the value's quarter from the comparative and the default period, so a long deck whose page default is a stale "Q3 FY25" still gives Q3FY26. (2) A year phrase dates a figure only when the figure's own sentence names no quarter: `_QUARTER_CUE` (`in Q2`, `sequentially`, `QoQ`, `quarter ended`, `previous quarter`, the worded quarter names) gates the `_FY_FRAME` branch of `_frame_period`, so a call's "improved by 27 basis points in Q2 ... came in at 7.52%" stays Q2FY26 and "came down sequentially ... 7.31%" stays Q2FY27 instead of taking a prior sentence's FY. The `lq` step at the period read (`\bin Q([1-4])\b`) was not the cause: it fires and `_frame_period` then overwrote the quarter from the earlier sentence's year phrase. A figure whose own sentence names no quarter keeps the year phrase (`run rate of about INR 10,000 crores a year` under an earlier "for FY26" frame is FY26). (3) `_PLAN_LEAD`'s 90-char look-behind stops at the label's sentence start, so "should come back to double-digit growth" in the prior sentence no longer drops the Q4FY26 call's "improved by 4 basis points in Q4 ... 7.41%" row. (4) `_ytd_period` names a Q4 year-to-date flow `FY26`, not `FYFY26` (it appended the whole "FY26" capture group to "FY"). Evidence on `w_t081c.db`: BAJFINANCE `cost_of_funds_pct` 7.52 Q2FY26 (call `0a3c2353` p4), 7.31 Q2FY27 (call `3edbe0c3` p4), 7.41 Q4FY26 (call `8883ebf2` p4, a row the old build dropped), deck rows 7.52 Q2FY26, 7.45 Q3FY26, 7.41 Q4FY26, 7.40 Q1FY27 with the subsidiary pages 7.38/7.30/7.28 on the same quarters, and KEC `order_intake` 16,000 FY26 (was FYFY26); no `FYFY` label remains. `test_pilot3_kpi.py` 102 passed; `checkpages run` 146 (KEC 29 / BAJFINANCE 59 / HINDALCO 58; the fixture baseline is 145), A1 760/898 with BAJFINANCE 79 (from 78) and no company below its `a1_rebuild.json` count. Period-level diff against `pilot10.db`: 14 rows moved, 1 duplicate dropped, 0 added — BAJFINANCE call figures dated to the call's quarter (GNPA/NNPA 1.01 Q4FY26, provision coverage 60 Q4FY26, customer franchise 110.64 Q2FY26 and 124.43 Q1FY27, AUM 462,261 Q2FY26, deposits 69,766 Q2FY26), KEC `order_book` 1,200 FY27 -> Q1FY27, KEC EBITDA margin 7.1 FY26 -> Q4FY26, HINDALCO gross debt 12,200 (`india`) / 75,000 (`novelis`) FY26 -> Q4FY26 (a stock level that now carries the quarter label, not the year), SUNPHARMA market share 8.5 FY26 -> Q1FY27. The one dropped row is KEC p12's "EBITDA Margin at 7.1% against 6.9%" FY25 comparative, whose same figure survives as Q4FY25 on p2 and in the p18 table. Left as before, no rule: MARUTI 538,994 domestic volume stays FY26. `pilot10.db` itself was not rebuilt (read-only data root); the controller runs the same build to move the live rows.
- **`transcript_statement`**: one row per sentence of management speech (md, ceo, cfo, coo, chairman, mgmt) with speaker, role, section (prepared|qa), topics (comma list, `other` if none), period_discussed and period_source (sentence|call), numbers_json (value, unit, period, raw), statement (whitespace-normalised), quote (literal slice), is_fragment (cut by a page break; stored on the page where it starts), named `entities` (capitalised multi-word spans and all-caps/hyphenated names that pass a name cue — a following org/programme/place noun, a possessive, "from X"/"with X", a verb of agency — and are not a metric, a business abbreviation such as BFSI/TCV/ARPOB/HR/SEZ, or a phrase also written in lowercase in the same call; person names from the participant block, colon marks, titles, honorifics and direct address ("I'll ask Rakesh") are excluded; a comma next to one occurrence never drops a name for the whole call; single names after a preposition, a comma or before a place noun are kept for recall; longest span wins per statement; T-164 r7 also drops a title or a span ending in a metric/accounting word, wires lexicon/business_abbrev.txt into the single-token and all-caps gates, keeps an all-caps programme name in a list beside an amount (NGC), and requires a place/counterparty cue for an ordinary word; T-164 r8 emits the longest printed span, drops a token that only sits inside a longer printed name, a generic capability phrase and a learned or lexicon metric word, and treats the call's own "Name Pvt Limited (X)" expansion as the company) and `answer_turn` id grouping the sentences of one management answer (prepared remarks get their own negative ids, T-164 r7). Analyst questions are stored separately in `transcript_question` with an `analyst_question`/`analyst_questions` view. Analysts, IR and the moderator are not stored in `transcript_statement`; speakers who cannot be classified are counted in the run summary and not stored. Cover-letter text before the first real speaker is dropped. **Speaker rules (T-056 loop 3, 4 Nov 2026).** Three rule families place a speaker, no company name in code and `lexicon/topics.yaml`'s `people` untouched: (1) a **participants block** on the first three pages — a heading line (`CORPORATE PARTICIPANTS`, `Management representatives:`, `ANALYSTS`, `JOURNALISTS`) then name/title pairs, or a one-line "1. Name – Title"; management titles go through `_title_role` (cfo / md / ir / mgmt) and a name under an analysts/journalists heading is an analyst, never stored; a document label in the block ("Investor Call Transcript") is not a person; (2) the moderator's **"we have with us today A, B and C"** sentence names the management team; (3) **bare name lines** (2-4 capitalised words, no colon) are speaker marks only when the document has fewer than five real colon marks — the six colon-style transcripts never enter that path — and then only for a name in the participants block or a name line repeated 3+ times with speech after it (a participant's name followed by its title is not a mark). In the Q&A a name that answers right after an analyst three or more times, and was never introduced as an analyst, is `mgmt` (`after_analyst`); everyone else stays `unknown` and is only counted in `unknown_speakers`. A running footer whose page number changes is boilerplate (`boilerplate_lines` normalises digits before the repeat count), so it is masked and never enters a quote; and a media call has no moderator, so the moderator-keyed Q&A marker never fires — when a document has no moderator, the first participants-block journalist/analyst opens `qa` (4 Nov review). **Measured on the pilot10 copy:** ETERNAL 691 rows over 4 documents (Akshant Goyal cfo 474, Albinder Singh Dhindsa md 179, Kunal Swarup mgmt 38; Vijit Jain and Aditya Soman not stored), INFY 2,478 over 4 (Salil Parekh md 1,360, Jayesh Sanghrajka cfo 831, Rishi Basu mgmt 232, Nandan Nilekani mgmt 55), KEC 1,803 (unchanged); the participants block also recovered HDFCBANK's Keki Mistry (+102) and Kaizad Bharucha (+63), HINDALCO's Steve Fisher (+447) and SUNPHARMA's Dilip Shanghvi (+214) and Kirti Ganorkar (+58), because their names were never in the lexicon. BAJFINANCE, HINDUNILVR and SBILIFE are byte-for-byte unchanged; MARUTI stays 0 (its five `concall_transcript` filings are one-page cover letters). **Input (3 Nov 2026):** the transcript extractor reads the same documents as `kpi.py` — the pilot3 db's own `doc_page` when the `pages` part has built it (pages.db documents and their RapidOCR text, doc keys already the pilot3 ones), else the sandbox `docs`/`doc_text`. Reading only the sandbox had left `transcript_statement` on the sandbox's calls — 16,189 rows in all, with BAJFINANCE's newest call 2024-02-03 (925 rows) and HINDALCO's 2024-02-20 (971) while the held transcripts run to 2026-08 (KEC's sandbox does hold its 2026 calls: 14,293). With the pilot3 pages it holds KEC 14,294 rows over 63 documents, BAJFINANCE 4,626 over 22, HINDALCO 4,559 over 17 (23,479 in all). **Speaker turns:** a management introduction may carry a composite title ("Mr. Rajeev Jain, Vice Chairman and Managing Director", "Mr. Sandeep Jain, COO and CFO") — the words before the role are allowed; a known name is matched through an OCR slip or a short form ("Stish Pai" = "Satish Pai", "Dev Ahuja" = "Devinder Ahuja") when the surname agrees and the first name is a prefix or 0.8-similar. **Call period:** the "FY 2026 fourth quarter" / "fourth quarter of FY 2026" forms were read with the groups swapped (a `KeyError`); they now give `Q4FY26`.
- **Known limits (measured 4 Nov 2026, with `--pages-db`).** 37,213 rows (KEC 7,179 / BAJFINANCE 19,084 / HINDALCO 10,950; 35,588 on 3 Nov: the prose-as-table rows are gone and the mix/chart/business-revenue rules add their lines); 6,494 of them FY25-FY27 on 3 Nov. Generic labels (`margin`, `ebitda`, `revenue`) over-match in text-heavy pages, so read the confidence tier; a segment is reliable where the row's own label, a heading row or the figure's sentence names it (table, donut and business-revenue pages); `needs_ocr` pages (110 / 361 / 1,181 with pages.db) are extracted only after `pilot3.ocr` has read them and `--ocr-db` is passed.
### O3. pilot3 document collection (T-049)

`reality_engine/pilot3/docs_collect.py` (no model, no OCR, read-only on every store) collects every held document of KEC, BAJFINANCE and HINDALCO as dated page text for the pilot3 core database. The T-048 sandboxes held only `pilot60_history` (newest page 2024-03) and the BSE feed; the real store is wider.

```bash
python -m reality_engine.pilot3.docs_collect --out D:\RealityEngine\pilot3\pages.db [--symbols KEC,BAJFINANCE,HINDALCO] [--coverage <xlsx>]
```

- **Where it looks.** Folders named by NSE symbol or BSE code anywhere under `D:\RealityEngine\raw` (three levels: `pilot60_history\<SYM>\<bucket>`, `annual_report\<SYM>`, `deck\<SYM>`, `material_announcement\<SYM>`, `decks\bse\<code>`, `nse_announcements\*\attachments\<SYM>`), the legacy pile `D:\RealityEngine\pdfs\<SYM>\<TYPE>` and the old `reality_engine\data\pdfs|decks`; plus the sha256-named folders (`decks_full`, `concall_pdfs`, `kec_transcripts`, `results_pdfs`, `results_notes_refetch`, `deck_page_text`), where a file is taken only when its name (= its sha256) is a hash the stores record for one of the company's ISINs (`corporate_documents.sha256_hash`, `deck_sources`, `deck_figures.pages`, `ar_docs`, `raw_documents`). Every ISIN of `symbol_isin_history` (truth snapshot, else the store copy) is used, so BAJFINANCE's ISINs before and after 2025-06-16 both count. The same bytes filed under several announcements (a results PDF comes with the board-meeting outcome and again with the results filing) make one `doc` row dated by the earliest dissemination; every filing (NEWSID, attachment, `known_at`) is listed in `source_record.filings` and every path in `source_record.paths`. `doc_type` comes from what a store says about the exact file (sha256), else the BSE sub-category, else the folder; an `announcement` under the AGM sub-category with 100 pages or more is retyped `annual_report` (`retype_agm`).
- **Dating (filing records only).** The company site's transcript manifest (KEC), `bse_announcements.ann` by NEWSID or attachment name (the GUID in the file name), `corporate_documents` by sha256 / `bse_newsid` / id, `deck_sources`, `ar_docs`, `pilot60_history\manifest.csv`, NSE announcement jsonl. `doc.known_at` is the raw dissemination timestamp (`DissemDT`); the 15:30 IST day shift is the core builder's job. `doc_date` is the crawl date and is never used. A file no record dates keeps `known_at` NULL and counts as undated. `doc.isin` is the ISIN valid on the filing date. **A transcript cannot be known before its call** (T-049 review, 4 Nov 2026): the collector keeps the filing record as it reads it (except a re-filed old transcript, which the next bullet dates by its own printed call date), and the pilot3 build raises both dates to the call date printed in the document (`call_dates.py`, applied in `registry.build_doc`/`build_pages`, so `doc`, `doc_page` and every row derived from them inherit it; the KPI extractor applies the same clamp to its own transcript rows). A call date more than 400 days after the stored date is refused (a stray header date), and only the first three pages are read, so a dated comparison in the body never moves a document.
- **The first pages correct the record (T-161/T-159, 10 Nov 2026).** `reconcile_doc` runs at the end of `collect` and `collect_manifest` on the pages 1-3 text just stored. A document of 3+ pages whose first pages `doc_identity.classify_type()` reads as a transcript *and* which print the call's own moderator line (`doc_identity.moderator_line`; a call intimation's "followed by a Q&A session" is not enough) becomes `doc_type='transcript'` whatever the BSE category, with the record's type kept in `source_record.record_type`. A transcript whose printed call date (`call_dates.call_date`, the reader the build already uses) is more than 120 days *before* `filing_date` takes that date and `<date>T23:59:59`, with `source_record.date_source='printed'` and `record_filing_date`/`record_known_at` kept for audit; only pages 1-3 are read and a date is never moved later. The date rule is a transcript's only: a results PDF prints its period end (SAIL 2021-10-29 prints 2021-06-30) and a deck its period start (a HINDALCO Q4 FY25 deck filed 2025-11-21 prints "April 1, 2025"). `python -m reality_engine.pilot3.docs_collect --measure [--stores a.db,b.db]` prints, read-only, every document the rules would re-date and re-type (default `p20/p20new.db`, `u8/u8.db`, `q12/q12.db`, `pilot10/pilot10.db`); on 10 Nov 2026 it measured 0 re-dated and 15 re-typed (p20 7, u8 4, q12 4, pilot10 0). `stat["redated"]`/`stat["retyped"]` count them per company in a build.
- **Tables in `pages.db`.** `doc(doc_key, symbol, isin, doc_type, title, filing_date, known_at, source_path, sha256, pages, source_record, known_at_source)` and `doc_page(doc_key, page, text, method, known_at)` with the FTS5 index `doc_page_fts`: the sandboxes' `docs` / `doc_text` columns plus `symbol`, `isin`, `source_path`, `sha256`. `method` is `script_text` (PyMuPDF text layer, 50 characters or more) or `needs_ocr` (empty text; `pilot3.ocr` reads those pages and `build --part ocr`, or an explicit `build.py --ocr-db`, copies the result into `doc_page` as `ocr_rapid`). A re-run skips a document whose sha256 and pages are already stored. `doc_type` is one of `annual_report`, `deck`, `transcript`, `results`, `press_release`, `announcement`, `audio_link`, `other`.
- **`DOC_COVERAGE.xlsx`** (beside `pages.db`). `summary`: per company and type, documents, pages, `needs_ocr` pages, undated, newest filing date and `known_at`. `missing`: the FY25 and FY26 annual report; for Q1 FY25 to Q1 FY27 the results filing, investor deck and earnings-call transcript; announcements newer than the newest held document; BSE announcement attachments whose headline is held but body is not. `fetch_worklist`: each such headline with NEWSID, attachment and date. `runs`: counts per run, appended.
- **Fetching what is missing** uses the existing fetcher only: `python -m reality_engine.scripts.fetch_pilot60_history --fetch --universe D:\RealityEngine\pilot3\universe3.csv --window-start 2024-04-01 --window-end 2026-10-20 --out <profile>\raw\manifest.csv`, with `REALITY_DATA_ROOT` set to the main checkout's `reality_engine\data` (a worktree's data folder is empty). It writes `raw\pilot60_history\<SYM>\<bucket>\<newsid>.pdf` and appends to `pilot60_history\manifest.csv` (the shared manifest of every company); `--out` also writes the rows of this run's universe ISINs to that path with the same columns (T-204), and that is the `raw\manifest.csv` a profile's `docs_collect` reads. When the BSE API refuses a page (HTTP 400; PERSISTENT 2024 at page 6, TATACONSUM 2025 at page 2, INDHOTEL 2024 at page 1, 9 Nov) `api_rows` fetches that window again as two halves, down to two-week windows. A 200 reply that is not JSON (BSE serves an HTML error page) is retried like a 5xx, then split the same way; a window still refused is logged and skipped, not cached, so one company never stops the run and the next run asks again (23 Nov, test `test_fetch_bad_json.py`). A new company set needs this fetch (with `--universe <csv>`, the profile's window and `--out`) before its profile's `raw/manifest.csv` can exist; `docs_collect` fails without it. Since 16 Nov (R-009) `--nse-fallback` is on by default: every company the BSE feed returns nothing for (no scrip code, NSE-only, SME) is listed from the NSE corporate-announcements API in the same run; `--no-nse-fallback` turns it off. Its routine-skip rule (loss-of-certificate, Reg 74(5), newspaper, trading-window and PIT-code notices) is why those headlines stay in `fetch_worklist`. `--no-reuse` (T-241) skips the walk that links documents already held elsewhere (an hour on a busy HDD, 0 reused on the FY27 run) and trusts a manifest `ok` row without opening its file, so raw files `universe_to_drive` has moved to Drive are not fetched again; the resume step then takes under a minute instead of 17. `--stage-root C:/RealityEngine/stage/pilot60_history --pause-free-gb 40` (T-241, 24 Nov, Owner: downloads on C:) creates every `<SYM>/<bucket>` folder that does not exist yet on the SSD and junctions it into the raw root, so stored paths, `raw_store`, `raw_to_drive` and the Drive layout are unchanged while new PDFs are written to and read from C: (folders that already exist on D: keep filling there); downloads pause, never stop, while C: has less than the given free space, and `universe_to_drive --delete` frees it (test `test_fetch_stage_root.py`). `python -m reality_engine.scripts.prestage_raw` (T-241, 24 Nov) moves a company's real `<SYM>/<bucket>` raw folders from D: to `C:/RealityEngine/stage/pilot60_history` with robocopy and junctions them back (paths unchanged; an open file keeps its folder on D:), so a store build's random PDF reads hit the SSD and the HDD sees one sequential copy: `universe_follow_build` stages each batch before launching it (and treats a `cNN` folder touched in the last hour without a measure json as a build still running), and `--root <build root> --universe <csv> --ahead 2 --loop` stages the next unbuilt companies after each one a running `tg_measure_build` shard is building (test `test_prestage_raw.py`). `--order company` (T-241, 23 Nov) fetches one company's filings together (symbol, then bucket, then date) instead of ARs/results first across all companies, so a company's store can be built while the fetch runs: `python -m reality_engine.scripts.universe_follow_build --root <root> --shards N --batch 5 --window-start 2026-04-01` polls the fetch manifest database, treats a company as ready when none of its rows is still `pending` and one is `ok`, rewrites `<root>/manifest.csv` with the ready companies' ok rows and runs `tg_measure_build --only <next batch>` per idle shard (logs `<root>/build_sN.log`, `<root>/follow_status.log`); it exits when no row is pending and every ready company is built.
- **HP OCR into a built store (R-010, 16 Nov).** `tg_hp_ocr_night` writes `cNN/ocr/ocr_textrec.db`; copying it to `cNN/cNN_ocr.db` (the file `build.ocr_inputs` reads) and running `store_repair --part pages` fills the `needs_ocr` pages of `doc_page` and feeds comparatives and kpi. In `kpi.extract_company` a page that has a text layer AND an OCR reading reads its table from the layer first; OCR rows are added only for (metric, dimension, period) cells the layer lacked and carry the OCR method; a cell both read with different values keeps the layer's value and is counted as `ocr_conflict` in the part's stats, the first 50 listed in `ocr_conflicts` (doc_key, page, metric, period, layer and OCR values); each source is read in its own try, so a layer that raises still leaves the OCR rows; a scanned page (its text is the OCR text) is read from OCR alone. `transcripts.py` (R-011) ignores cover-letter fields (`Fax`, `Encl`, `BSE ...`, `NSE ...`) as speaker labels, and `call_date_of` is `call_dates.call_date` (a date a call cue such as 'held on' or 'conducted on' introduces, also when the cue ends one line above the date, either day order, any case; else the first date printed) before `known_at`, so a cover letter's own date and a 'previous call on <date>' are not the call date when the letter names the call date with a cue; a letter that prints its own date and an uncued call date still gives the letter's date.
- **State, 3 Nov 2026** (`pages.db`, `DOC_COVERAGE.xlsx` under `D:\RealityEngine\pilot3`): KEC 621 documents / 5,454 pages, BAJFINANCE 629 / 9,391, HINDALCO 749 / 8,412; 958 of 23,257 pages are `needs_ocr`. Newest `known_at`: BAJFINANCE 2026-10-19, KEC and HINDALCO 2026-10-16. What remains in `fetch_worklist` (46 / 117 / 152 headlines) is the routine notice types the fetcher skips on purpose, plus one KEC large-corporate disclosure, one BAJFINANCE record date and 8 text-only announcements with no attachment. Not held because not yet filed or not in any feed: Q2 FY27 results, deck and call for all three, and the BAJFINANCE/KEC/HINDALCO announcements after 28 Sep / 16 Oct 2026 (the BSE feed in `bse_announcements.db` ends there; NSE announcement records exist for none of the three).
- **Test:** `reality_engine/tests/test_pilot3_docs.py` (fixture stores and PDFs: dating, dedupe, `needs_ocr`, FTS, idempotence, coverage workbook, and the printed-pages rule end to end) and `reality_engine/tests/test_docs_collect.py` (the printed-pages rules as pure text: the six misdated q12 calls, the moderator gate and the cases that must not change).

### O15. Annual-report note tables: ratings, concentration, related parties (T-091, 6 Nov 2026)

`reality_engine/pilot3/notes.py` fills three tables from `doc_page` text only, for any listed company: no company
name, page number or per-company rule in code (wording in `pilot3/notes_lexicon.yaml`), no model, no network. Build
part `notes` (after `pages`; honours `--symbols`, deleting and rewriting that company's rows), DDL in
`pilot3/schema.py` (`rating_event`, `concentration`, `related_party_txn`, indexes `ix_re/ix_conc/ix_rpt`), and the
three names are in the `pilot3_sql` table list in `plugins/reality-data/server/server.py`.

- `rating_event`: agency/instrument/rating/outlook/action from a rating table (`Rating agency` + `Programme` +
  `Ratings assigned`, or `Rating agency` + `Rating` + `Outlook`), the migration cell giving the action (`Nil` =
  reaffirmed); a prose sentence naming one agency and its ratings is the same row; "has not obtained any credit
  rating" is `not_rated`; a rating-linked clause in any filing (coupon step-up on a downgrade, recall right) is
  `trigger` with the clause in `trigger_text`, which is why the reader also reads `announcement` documents.
- `concentration`: bucket (top 5/10/20, single largest) or population (all trading houses, all dealers) x measure
  (share of deposits/advances/exposure/revenue/purchases/liabilities), one row per printed year column read from its
  own header, plus the prose form ("the top 20 depositors comprised of 4.81% of total deposits").
- `related_party_txn`: a related-party note found by wording, its continuation pages followed for up to four pages;
  each row a counterparty (corporate-suffix name or a party heading such as "Remuneration to KMP") with the printed
  heading as `txn_type`, one row per year column, `basis` keeping standalone and consolidated apart.
- `basis` comes from the page's own header (`not_stated` where it prints none); `entity` from `company.name`;
  `known_at` from the document.
- Measured on the `pilot10` copy (`--part notes`, all ten companies, **11.0 s**): 84 `rating_event`, 74
  `concentration`, 722 `related_party_txn` rows; BAJFINANCE p373/p374, INFY p125/p241/p320, ETERNAL p181/p273/p387,
  MARUTI p115, HDFCBANK p415 and KEC p76 all read as the ticket lists them; hand read 15 random rows per table
  against their pages, every sampled row anchored and right after the transaction-word and corporate-suffix guards.
  Known limits (party-category notes with no year pair, a note continuation past four pages, a wrapped entity name)
  are in `docs/PILOT3_BLUEPRINT.md` section 9f. Test: `reality_engine/tests/test_pilot3_note_tables.py`.

### O17. Holiday copy detector for `daily_price_delivery` (T-089, 6 Nov 2026)

`reality_engine/scripts/price_holiday_copies.py` reads the store read-only and lists every stored date whose rows repeat the previous stored date exactly on `open/high/low/close/prev_close/total_volume/num_trades/deliverable_volume`, with date, weekday, row counts, share identical and the NSE-holiday label. 6 Nov 2026 run: 57 dates / 113,195 copy rows (56 non-session dates, 111,535 deletable; 2021-11-04 is the Muhurat session overwritten by the prior file and must be replaced, not deleted); `--apply-plan FILE` writes the (date, symbol) rows a delete would remove and deletes nothing. Copies are written by `nse_client.fetch_bhavcopy` stamping `DATE = target_date` on the fetched file without checking the file's own date, via `pipeline/backfill.py`. Test: `reality_engine/tests/test_price_holiday_copies.py`; evidence and reader impact: `.tmp/T-089_report.md`.

**Fixed 7 Nov 2026 (T-099).** `reality_engine/scripts/price_holiday_fix.py --db ... --plan ... --backup-dir ... [--apply]` re-checks that every plan date is still an exact copy (stops otherwise), backs the whole table up to parquet, deletes the plan rows and replaces 2021-11-04 with the EQ/BE rows of `mkt_nse_full_daily`, then recomputes indicators per 400-symbol chunk (`HistoricalBackfillManager.recalculate_all_technical_indicators(symbols)`, about 1 GB RAM). Run: 111,535 rows deleted, 2021-11-04 now 1,794 NSE rows (INFY close 1,708.7, volume 483,407). The restore exposed one more copy: 2021-11-05 (Diwali holiday, no NSE row) held the real Muhurat data one day late, so its 1,659 rows were deleted too and those symbols recomputed. Re-scan: no holiday copies, 3,081,572 rows. Backup `D:\RealityEngine\backups\T-099\daily_price_delivery_before_T-099.parquet` (3,194,632 rows). Writer guard: `nse_client.fetch_bhavcopy` now refuses a file whose own `DATE1` is not the asked date (a stale cache is quarantined and fetched once more), and `find_recent_trading_days` caches or counts a day only when its file prints that date (`bhavcopy_file_dates`, `bhavcopy_text_date_ok`; test `reality_engine/tests/test_bhavcopy_date_guard.py`).

### O18. Where every document is: `doc_locations.py` (T-101, 7 Nov 2026)

`reality_engine/scripts/doc_locations.py` reads four catalogs (`corporate_documents`, `raw_documents`, `deck_figures.db:deck_sources`, `results_notes.db:docs`) and a full listing of the Drive archive. The listing is made with `rclone lsjson -R --files-only --hash --fast-list gdrive:InfoDiffusion_archive/<folder> > listing_<folder>.json` for `pdfs`, `D_pdfs`, `decks`, `results_pdfs` and `macro_pdfs`: 94,503 files, about 540 GB, listed in 31 s, names and sizes only. It writes `doc_location` (one row per catalog row: `location_kind` disk+drive / disk / drive / not_held / not_held_no_file_ref, `disk_path`, `drive_path`, `drive_matched_by`) and `drive_unlinked` (Drive files no row points to) to `D:\RealityEngine\drive_index\doc_locations.db`. Disk is the stored path, a sha-named file in the raw store, or the same `_<hash8>_<rest>` name under `D:\RealityEngine\pdfs` with a drifted date prefix; Drive is the stored path, the drifted name, or a sha256-named file. A second archive folder of the same name (Drive id `1aSQEfkMMGmpEpDDq7tI9MH7kmNJNemTH`, the 17 Oct browser upload, 33,276 files, 100 GB, visible only through the `gdrive_ro` remote because `gdrive` has `drive.file` scope) is read as `listing_arch17.json` (`rclone lsjson -R --files-only --hash --fast-list gdrive_ro: --drive-root-folder-id <id>`), and a drifted name also matches under another prefix by its last two folders (`hash_suffix_other_folder`). Run 7 Nov over 235,010 rows: disk+drive 54,018, drive 98,960, disk only 346, not_held 13,535 (a path or hash is recorded but no file exists on this machine or Drive), not_held_no_file_ref 68,151 (a link never downloaded: 37,142 other filings, 15,633 announcements, 10,592 annual reports). Drive files linked to no row: 2,822, of them 2,103 in the second archive.

**Moving raw files to Drive (T-102, Owner 7 Nov: raw files only on Drive).** `reality_engine/scripts/raw_to_drive.py --root ... --listing-dir ... --manifest ... hash compare upload delete [--delete]` hashes every non-database file (md5, Drive's own hash), marks it `on_drive` when any Drive file has the same md5 and size, uploads the rest to `gdrive:InfoDiffusion_archive/msi_raw/<root>/<rel>` with `--checksum`, and deletes a local file only when its md5 and size are on Drive; `--keep <prefix>` (repeatable) is never uploaded or deleted, used for the research library `D:\RealityEngine\raw\user_research`, which stays local by Owner's ruling. Delete removes only files under this call's `--root` folders, matched on folder boundaries (`raw_other` is not under `raw`), and refuses to run without a root (T-215, 15 Nov); `--keep` matches on folder boundaries too. T-209 (15 Nov): the shareholding XBRL raw folder `D:\RealityEngine
aw
se_shp_xbrl_universe` (27,307 files, 0.3 GB) went to `gdrive:InfoDiffusion_archive/msi_raw/nse_shp_xbrl_universe` this way and the local copy was deleted after the md5 and size check; the folder is now empty.

**Universe raw files and stores to Drive while the build runs (T-241, 23 Nov 2026).** `reality_engine/scripts/universe_to_drive.py --root D:/RealityEngine/tg_build/universe_fy27 [--delete] [--once] [--dry-run]` polls the follow build: every finished `cNN/cNN_measure.json` not yet recorded in `<root>/to_drive.db`, mapped to its ISIN and symbol by queue position in `<root>/universe_fy27.csv`, is moved. Raw: that ISIN's `status='ok'` paths from `pilot/pilot60_history_manifest.db` go through `raw_to_drive` with the new `--files-from <list>` option (hash, upload and delete then act on exactly those files; `--root` and the `msi_raw/<root>/<rel>` layout are unchanged), and `--delete` removes a local file only when its md5 and size are on Drive and only after that company's measure json exists, so a running build never loses a file. Stores: `cNN.db` and `pages.db` are copied with the sqlite backup API (a consistent snapshot of the live WAL database; `-wal`/`-shm` are never uploaded) to a temp file beside the store, md5-checked, `rclone copyto` to `gdrive:InfoDiffusion_archive/universe_fy27/stores/cNN_<SYM>/`, then md5-checked again on Drive; a file whose md5 is already on Drive is skipped. All rclone calls use CREATE_NO_WINDOW and no shell. The raw upload passes `--copy-links` (24 Nov): fetch `--stage-root` folders are junctions to C:, and rclone skips a junction without it. Each pass moves all finished companies' raw files in one `rclone copy` and one Drive listing (24 Nov: per-company listings of all of `msi_raw` cost minutes each). A manifest path with no local file is not counted against a company (earlier raw_to_drive runs moved it under their own manifest db); only a file still on disk and not on Drive blocks the record. `--stores-remote gdrive:InfoDiffusion_archive/tg_full394/stores` with `--root C:/RealityEngine/tg_build/full394 --universe <root>/universe394.csv` runs the same move for the 394 build (24 Nov, its raw folders are prestaged on C:). Keep the default `--raw-manifest` (the shared `D:/RealityEngine/drive_index/raw_to_drive.db`): `raw_store` finds a moved file only through that manifest (24 Nov: a first run on a separate C: manifest was merged back, 437 rows). A company whose measure json lists a failed part, or that held raw files but read 0 pages, is never moved (24 Nov: the 38 make_profile failures had their raw moved, so a rebuild found nothing; `build_ok`). `raw_store` now waits (60 s timeout, 3 tries) for a busy manifest and raises if it stays unreadable, remembering the failure for 300 s so a busy manifest costs one wait, not one per page; `page_route` re-raises that error instead of misrouting the page; before 24 Nov it silently loaded no rows, so every moved file looked not held and a build wrote an empty store (universe c11). Two runs (universe and 394) share that manifest: since 24 Nov `open_manifest` and the state db wait up to 600 s for a writer and `step_hash` commits every 50 files (a 2,000-file hash transaction made the other run fail every company with "database is locked" for an hour, so nothing was deleted and C: filled). A company is recorded only when every step passed; a failure keeps the local files, prints the error and is retried on the next poll (`--poll`, default 300 s). Each pass ends with a `<time> poll: N stores this pass` line, so `job_watch` tells an idle poller from a stalled one (24 Nov). `--dry-run` lists the not-yet-moved companies and raw/store byte totals without hashing, uploading or deleting; the 23 Nov dry run on the real root listed 9 built companies (0.44 GB raw, 118.4 MB stores). Test `reality_engine/tests/test_universe_to_drive.py` (fake rclone, no network; also covers the `--files-from` scoping) plus the existing `reality_engine/tests/test_raw_to_drive.py`.

**Fetch on demand (T-102, 7 Nov 2026).** Once a file is deleted locally, every raw reader goes through `reality_engine/raw_store.py`: `RawStore` loads the manifest (`D:\RealityEngine\drive_index\raw_to_drive.db`, `local_file.root/rel/md5/drive_path`; only rows with a `drive_path`) once and keys it by `(root, rel)`, never by the stored mixed-slash `path`, so a path maps by which configured root it sits under (`raw` -> `RAW_ROOT`, `pdfs` -> `PDFS_LEGACY_DIR`). A reader asks `exists(path)`, `walk(folder)`, `glob(folder, pattern)` or `subdirs(folder)` and sees Drive-only files as if they were on disk. `local(path)` yields the local file, or downloads the Drive copy into a `raw_fetch_*` temp folder, checks the manifest md5 and deletes it when the `with` ends; `prefetch(paths)` fetches a whole company in one `rclone copy --files-from` per Drive top (8 transfers, `--checksum`) and deletes the temp folder once, so a job is one download and one delete. `shared_cache(max_bytes=3 GiB)` (T-242, 26 Nov 2026) is the thread-pool form: inside the block every thread of the process fetches a Drive-only file once (a second thread wanting a file already being fetched waits for that one download), files above the cap are deleted least-recently-used first and never while a page is reading them, and the `raw_fetch_*` folder goes on exit, also on an exception; nothing changes outside the block. `REALITY_RAW_FETCH=0` turns Drive off for tests and offline runs; rclone comes from `shutil.which("rclone")` (`RCLONE_BIN` overrides). Switched readers: `pilot3/docs_collect.py` (`discover`, `collect`, `collect_manifest`: one `prefetch` per company), `comparatives._open_pdf`, `kpi._pages_docs`/`_doc_sources` (`_pdf_context` holds an open document inside the store's `local`), `pilot3/hp_ocr.py` (`_resolve_pdf`, `write_plan`), `pilot3/ocr.py` (`pending`, `run`) and `plugins/reality-data/server/lookups_docs.py` (`_local_pdf`, `_pdf_page_text`); `doc_identity.resolve_file` answers a file the manifest maps to Drive as `drive` (its remote from the manifest) instead of `not_held`, so the identity scan keeps its bounded 50-file fetch sample (`DRIVE_FETCH_LIMIT`) and never downloads every row. A generator that yields an open PDF keeps its `local` scope open while the consumer reads the pages, because Windows cannot delete a file PyMuPDF still holds. Test `reality_engine/tests/test_raw_store.py` (fake rclone; 15 passed on 26 Nov, 3 of them `shared_cache`; with `test_raw_to_drive.py`). Step 4's KEC comparison (7 Nov, after the full upload): with two empty roots `docs_collect` built 621 docs / 5,454 pages in 326 s, the same as the real-root run (122 s) doc for doc, page for page and by page-text hash, and left no `raw_fetch_*` folder. Manifest roots the store maps: `raw` (`REALITY_RAW_ROOT`), `pdfs` (`REALITY_PDFS_LEGACY_DIR`) and `sandbox` (`REALITY_SANDBOX_ROOT`, default `D:\RealityEngine\sandbox`, the pilot loop copies `kpi` and `hp_ocr` read); the scratch roots `ocr_large_20261101`, `ocr_test_20261101` and `tmp_notesfix` are archived under `msi_raw/<root>` but no reader maps them. The HP has no rclone: its `C:\RE\{raw,sandbox,ocr_large,jobs}` were hashed there (manifest `hp_raw/hp_manifest.db`, copy in `D:\RealityEngine\drive_index\hp`), compared on the MSI, and the files not already on Drive went up as one tar per root, `gdrive:InfoDiffusion_archive/hp_raw/hp_<root>.tar` (members are `<root>/<rel>`, md5 checked against the local tar), then deleted on the HP; no reader maps them, so restore with `rclone copy` plus `tar -xf`. During testing new fetches may write raw files locally again (Owner, 7 Nov); sweep them with the same `hash compare upload delete`.

**Drive files other machines uploaded (T-126, 8 Nov 2026).** The manifest listed only this laptop's uploads, so files the MSI, the 17 Oct `arch17` upload, `pdfs/`, `D_pdfs/`, `decks/` and `results_pdfs/` put on Drive were invisible to every `RawStore` reader (the fresh6/hold6 stores stopped at March 2024 although 282 of their 308 FY25-FY27 transcripts, decks and annual reports were on Drive). `python -m reality_engine.scripts.drive_index_unlisted --listing-dir <dir> list index [--dry-run]` lists each Drive top with `rclone lsjson -R --hash` (arch17 through `gdrive_ro:`), writes every file to manifest table `drive_file` (drive_path, size, md5, sha256, drive_id, root, rel), and gives each file no `local_file` row names a row `status='on_drive_unlisted'`, `path='drive:<drive path>'`, mapped by `MAP` (`pdfs/`, `D_pdfs/`, `msi_raw/pdfs/`, `arch17/.../pdfs/` -> root `pdfs`; `msi_raw/raw/` -> `raw`; `decks/`, `results_pdfs/` -> `raw/decks/`, `raw/results_pdfs/`); a (root, rel) already served is left alone, and the manifest is backed up first. 8 Nov run: 186,751 Drive files, 85,933 unlisted, 79,421 added, 6,160 same path, 352 unmapped (`hp_raw` tars and other tops). A Drive file the manifest already names can still lack its own path: T-102 matched any Drive copy by md5, so `pdfs/ANANDRATHI/CONCALL_TRANSCRIPT/f.pdf` was recorded only as the Drive copy of `raw/concall_pdfs/<sha>.pdf`, and a reader asking for `D:/RealityEngine/pdfs/ANANDRATHI/...` found nothing (130 of the 170 q12 rows). Every listed file now gets a row for its own mapped (root, rel) unless that key is served; second run added 43,411. `drive_file.sha256` lets a reader find a file by the hash `corporate_documents.sha256_hash` records. Re-run after any other machine uploads. Test `reality_engine/tests/test_drive_index_unlisted.py`. A profile build reads only its own raw `manifest.csv` (`collect_manifest`), so a newer document needs a manifest row too: `collect_manifest` now builds its store from the default roots plus the profile's raw root, so a row may name a file under the old D: PDF pile (`D:/RealityEngine/pdfs/<SYM>/<TYPE>/<file>`) that only Drive holds. 8 Nov q12 build (fresh6 + hold6 companies): 170 FY25-FY27 transcripts, decks and annual reports from `corporate_documents`, matched to Drive by `drive_file.sha256` then file name, were added as rows (`source='corporate_documents'`, bucket from the doc type).

**Owner's ticket board (10 Nov 2026 rework).** `reality_engine/scripts/ticket_board_report.py` writes `D:\RealityEngine\reports\ticket_board.xlsx` (summary + one sheet per group: Open, In progress, Pending a bottleneck = WAITING/LOOKING, Closed (resolved) = DONE or DROPPED as merged/done/fixed/built, Sidelined = other DROPPED) and the same `ticket_board.html`, from `tasks/TASKS.md` + `tasks/TASKS_DONE.md`, reading `tasks/tickets.jsonl` for why/close_when/owner/links/history when that sidecar exists (the line format is unchanged; section 3 states the storage choice and why). Columns now include Why, Close when, Owner, Last change, Links. It is Owner's source of truth, so it is rewritten after every `task_board` add/set/done/drop and by the `post-commit` hook (installed by `doc_gate.py --install`) when a commit on main touches `tasks/TASKS*`. One-way sync; a file open in Excel is reported and retried at the next sync. `REALITY_TICKET_BOARD_SYNC=0` turns it off; `REALITY_REPORTS_DIR` moves it. Test `reality_engine/tests/test_ticket_board_report.py`. Owner retired the 3-7 Nov reports on 8 Nov (answer checks, model-vs-store, dig, second read, re-ask, embedding, OCR, night-loop, doc-identity scans, database inventory): they are no longer in `D:\RealityEngine\reports`; copies are on `gdrive:InfoDiffusion_archive/reports/retired_2026-11-08/` under the same names.

**Session-start budget (8 Nov 2026).** `load_context.py` reserves the ticket card and the `More state` footer before adding optional STATE sections, and adds the decision-log headings last, only while under `LIMIT` (9,800; Claude Code cuts hook output at 10,000). The rulings and STATE's `Now` / `Next action` always print whole. The two caps (RULINGS 8,000 + STATE 4,000) exceed the hook budget together, so keep the pair under ~9,000 in practice (8 Nov: 6,943 + 2,363). Since 13 Nov it also prints one pointer line to the newest `tasks/JOURNAL.md` entry (`latest_journal`; `JOURNAL_LINES` carry-forward bullets, 0 while RULINGS sits at its 8,000 cap; test `test_latest_journal_points_to_the_newest_entry`). The journal (Owner, 13 Nov) keeps the WHY across sessions: work done, what worked, what failed and why, improvements; written at ~400k context and at wrap-up.

**Standing-rules sheet (Owner, 8 Nov 2026).** `reality_engine/scripts/standing_rules_report.py` writes `D:\RealityEngine\reports\standing_rules.xlsx` (+ `.html`): every ruling in `tasks/RULINGS.md` with how it reaches each session: session-start prompt (`load_context.py`), MCP `project_rules`, the dsh context pack, the code gate that refuses the action (`[check: ...]` tags via `CODE_GATES`, untagged ones via `CODE_EXTRA` regexes) and the Claude memory files sharing its words (keyword score >= 0.25); sheet Mechanisms says where each lives, whom it reaches and whether it is enforced. The post-commit hook rewrites it when a main commit touches `tasks/RULINGS.md`; `python -m reality_engine.scripts.ruling add ...` rewrites it in the same command that appends a new ruling (T-127). Test `reality_engine/tests/test_standing_rules_report.py`. The `code_worker_limit` gate text says max 4 (10 Nov; `DSH_WORKER_MAX_CODE_WORKERS` overrides). 5 Dec 2026: the agy-worker `CODE_EXTRA` row is gone with that plugin and the Skill / plugin mechanism row names `.claude/skills/*`, `reality-data` and `code-tools`; the dsh-worker gate rows remain in the code but the dsh-worker server is unregistered, so they no longer refuse anything.

**Per-run answer report (Owner, 8 Nov 2026).** Every question/answer run ends with `python -m reality_engine.scripts.answer_run_report --run <graded.jsonl> --name <topic>`: `D:\RealityEngine\reports\YYYY-MM-DD_<topic>.xlsx` (sheets Summary, Answers, Errors, Documents, Root causes, Wishlist) and `..._answers.csv`. One JSONL object per question: run_id, qid, symbol, question, reframed_question, as_of, use, kind, tools, answer, sources [{doc_key, doc_type, page, known_at}], grade (right/partly/wrong/not_held/scope_out), error, root_cause (raw_missing, not_extracted, wrong_row, quarantined, routing, reading, compute, question), fix, source_if_missing; an unknown grade or root cause is refused. Test `reality_engine/tests/test_answer_run_report.py`.

**Asking a test store from the shell (T-124, 8 Nov 2026).** The reality-data MCP serves one pilot3 database per server start. `python -m reality_engine.scripts.p3ask --db <file.db> <tool> key=value ...` runs the same `lookups_pilot3` (kpi, fin, ratio, holding, statements, guidance, docs, search, sql), `lookups_semantic` (`semantic`), `lookups_tech` (`tech`), `lookups_ratings` (`ratings`, which reads the outside-doc rating store named by `REALITY_RATINGS_DB` instead of `--db`, T-139) and `calc` code against any build, values parsed as JSON where they parse, reply printed as JSON; errors come back as data like the MCP's `_safe`. `catalog` (T-135, `plugins/reality-data/server/calc_catalog.py`, `name=list` lists the ids) runs the named formulas. Used so a subagent with only a shell can answer questions on a hold-out store (q12) exactly as a model on the MCP would. Tests `reality_engine/tests/test_p3ask.py` and `reality_engine/tests/test_calc_catalog.py`.

**T-179 raw SQL A/B harness (10 Nov 2026).** `p3ask page doc_key=<key> page=<n> [to_page=<n>] [as_of=] [max_chars=]` returns the text of up to 5 pages of a held document (typed page read, available in both arms). `p3ask` gained `--qid <id>` and `--log <file.jsonl>` (also env `P3ASK_QID` / `P3ASK_LOG`; the flags go before the tool name); with a log it appends one JSON line per call (ts_start, ts_end, seconds, qid, tool, args cut at 300 chars, ok, rows_returned, reply_bytes) and never changes the printed reply or fails the call. Env `P3ASK_NO_SQL=1` makes p3ask refuse the `sql` tool with `{"error": "sql tool is not available in this run; use the typed tools"}` and drops `sql` from its tool list. In `plugins/reality-data/server/server.py`, env `REALITY_DATA_NO_PILOT3_SQL=1` leaves `pilot3_sql` unregistered and removes it from the server instructions; default behaviour (env unset) is byte-identical. `reality_engine/scripts/sql_ab_sample.py` draws the test questions (`--quotas`, `--max-per-company`; default 120) with a fixed `--seed` (default 20261110): 60 from pilot10 (20 graded R, 40 graded P) and 60 from u8 + q12 (30 graded right, 30 not right; scope_out excluded), stratified by company (no company over 12), writing `questions.csv` (qid, symbol, store path, as_of, question, earlier_grade, source_run) to `--out`. `answer_run_report` gained `--call-log <file>` to add per-answer columns calls, calls_by_tool, sql_calls, tool_seconds, first_call_ts, last_call_ts, wall_seconds; output without the flag is unchanged. Tests: `reality_engine/tests/test_p3ask.py`, `reality_engine/tests/test_sql_ab_sample.py`, `reality_engine/tests/test_answer_run_report.py`, `plugins/reality-data/tests/test_server_no_sql.py`.

**7 Nov 2026 clean-up (Owner).** Deleted, not uploaded: the old pilot designs `reality_engine/data/pilot/pilot60/`, `reality_engine/data/pilot/v4/`, `D:\RealityEngine\pilot\`, the deck-chunk store `chunks_v2` and their backups under `D:\RealityEngine\backups` (20.4 GB; list in `D:\RealityEngine\drive_index\deleted_old_pilot_designs_2026-11-07.json`). The live reality-data server never read them; the old `reality_engine/pilot/*` and `reality_engine/query/*` code and their tests still name them and will fail if run. Moved to Drive with `rclone move --checksum` (same folder names under `gdrive:InfoDiffusion_archive/`): the stale vector indexes `vector_index`, `vector_index_nemotron8b`, `vector_index_qwen8b`, `vector_index_qwen8b_ar`, `lancedb`, and the server's `.cache` (to `reality_data_cache`), so dense search in `search_docs` reports unavailable until a re-embed after the schema is final. `concall_facts.db` stays: the server's `facts()` tool reads it. Manifest `D:\RealityEngine\drive_index\raw_to_drive.db` (`local_file`: path, md5, status, drive_path, deleted_at) is the map from an old local path to its Drive copy. Test `reality_engine/tests/test_raw_to_drive.py`. Not covered yet: raw-store folders with no catalog (`D:\RealityEngine\raw\material_announcement`, `nse_announcements` and others), and the HP laptop. Test: `reality_engine/tests/test_doc_locations.py`.

**Model-read rows withheld (T-103).** `plugins/reality-data/server/core.py` labels every `facts()` row `extraction=filed_xbrl` or `extraction=model_read` (the latter also `verified=false`); the three model-read stores `ar_facts`, `deck_figures` and `concall_facts` were extracted by AI models in October 2026 and never hand-verified, so a default answer withholds them and counts them in `model_read_withheld`, returning them only with `include_model_read=true` or an explicit `kind` of `ar`/`deck`/`concall`. Filed `results_xbrl` ranks first: source rank 0 in `_fact_rank` (was 1) and `results` leads the financials/segments interleave. `search_docs()` drops its `ar_facts` annual-report leg unless `include_model_read=true`, then labels those hits `extraction=model_read`. Tests: `plugins/reality-data/tests/test_reality_data.py` (`test_facts_withholds_model_read_rows_by_default`, `test_facts_include_model_read_labels_and_ranks_xbrl_first`, `test_facts_explicit_ar_kind_keeps_model_read_rows`) and `plugins/reality-data/tests/test_search_docs.py` (`test_model_read_quotes_withheld_unless_requested`).

### O19. Research prototypes: which held facts move forward returns (T-118, 8 Nov 2026)

`reality_engine/research/factor_weights.py` (tests `reality_engine/tests/test_factor_weights.py`, 22
passed) builds a monthly point-in-time panel from the dated DuckDB snapshot, 2021-01 to 2026-10,
93,057 company-months over 2,266 companies, and ranks 35 held facts by forward 6/12/24-month total
return over the Nifty 500 TRI: rank IC with Newey-West t-stats, quintile spread, size terciles,
period split, a Fama-MacBeth joint model, sector re-rating and the 12-month price-move split by
sector. `python -m reality_engine.research.factor_weights --out .tmp/t118` (~110 s, read-only
snapshot, DuckDB memory_limit 5 GB) writes `factor_ic.csv`, `fama_macbeth.csv`, `sector_split.csv`,
`coverage_by_year.csv` and `T-118_factor_weights.html` there. Method, the PIT rule, coverage per
year, the ranked factors per horizon and the store limits it found (2019 quarterly filings, the 2022
shareholding backfill): `docs/research/T-118_factor_weights.md`.

### O19b. Point-in-time factor rewards (T-207, 13 Nov 2026)

`reality_engine/research/factor_rewards.py` (tests `reality_engine/tests/test_factor_rewards.py`, 11
passed) imports the T-118 panel builder and asks the different question: at every month-end, which
factors had been rewarded over 6/12/24 months using only ICs whose forward return was already
realised (`known_date` = rebalance + horizon sessions). It reports the rewarded set, the share of
rated months (60% sign rule, |Newey-West t| >= 2, 12-month rating floor), the dated enters/leaves,
per sector group (sector merge reported), size tercile and Nifty 500 TRI regime, and a walk-forward
test of DYNAMIC (trailing rewarded set) against STATIC (first rated window frozen) and an
EQUAL fixed-convention score, with Benjamini-Hochberg over the 70% claims. Round 2 adds the T-118
block decomposition, block-balanced scores, the expanding PERSISTENT mode, the cross-horizon test,
the staleness table and (under `--placebo`) 20 seeded cross-sectional permutations as the empirical
false-claim rate. `python -m reality_engine.research.factor_rewards --out .tmp/t207` (261 s,
read-only snapshot, 5 GB limit; `--placebo` total 520 s) caches `panel.parquet` and writes
`rewarded_by_date.csv`, `mode.csv`, `shifts.csv`, `walk_forward.csv`, `round2_blocks.csv`,
`staleness.csv` (plus `placebo.csv`, `placebo_factors.csv` with the flag). Method, the reproduction
of the pooled T-118 ICs, the stable/shifting/thin tables and the unmeasured factors:
`docs/research/T-207_factor_rewards.md`.

### O19c. Structured universe store: ownership and balance sheet at universe scale (T-209, 13 Nov 2026)

`reality_engine/structured/universe_build.py` (tests `reality_engine/tests/test_structured_universe.py`: two SHP fixtures, a results fixture, idempotent re-parse, a revision keeping its own `known_at`, and the Blue Star 2024-06-30 known answer; `python -m pytest reality_engine/tests/test_structured_universe.py reality_engine/tests/test_pilot3_shp_holder.py -q` -> 10 passed) builds one SQLite store, `D:/RealityEngine/structured/structured_universe.db`, for every NSE company with a filing since 2024-04-01. Script only: no model calls, no network except the raw XBRL fetch. The SHP parser is `reality_engine/pilot3/stores.py` `parse_shp_xbrl` (imported, never copied).

- `shp_category`: 149,155 rows over 3,060 ISINs from 27,306 parsed filings - promoter, public, fpi_total (the filing's own `InstitutionsForeign` line, never a sum of its components), mf, insurance, `other_dii` (derived: the `InstitutionsDomestic` summary less mf and insurance, written only when both are reported) and government, each with shares, pct and the percentage base (`pct_base_shares` / `pct_basis`).
- `shp_pledge`: 26,999 rows - encumbrance flags, promoter/pledged shares, the printed pledge pct and its basis (4,602 `of_promoter_holding`, 8,459 `zero_ambiguous`, 13,937 `none` where the filing has no encumbrance block).
- `balance_sheet`: 125,564 rows from 41,931 results filings (21,433 with rows) - total equity (`Equity`, else `ShareholdersFunds + MinorityInterest`), borrowings non-current/current/total, cash and total assets at the filing's own period end, plus `capital_employed` derived as equity + borrowings - cash (`is_reported=0`). Per half-year 2,458-2,846 companies at Sep/Mar and 19-155 at the other quarter ends; 323 results filings are skipped for having no broadcast/dissemination timestamp.
- `filing` / `bs_filing` are the coverage denominators. Every row carries `isin` (canonical through `symbol_isin_history` for SHP and `results_xbrl.filings_isin` for results), symbol, period end, basis, unit, source file and `known_at` (the exchange broadcast/dissemination time, never a crawl date).
- Gaps: 27 indexed SHP filings return NSE 404 and 26 carry a placeholder `.../-` link (kept as `pending` / `unusable`), one file (`SHP_195290_1350846_18012025044035_WEB.xml`) is corrupt at source; 722 distinct SHP period ends because initial/listing-date filings print their own instant (an April date) instead of a quarter end.
- Commands: `python -m reality_engine.structured.universe_build --fetch` (resumable, pooled sessions, throttled to ~6 req/s, stops itself when over 5 % of a rolling 100-request window fails twice), `--parse`, `--balance`, `--report`; no flag runs all four. `--report` writes `coverage.csv` (per period: companies with a row / companies with a filing) and `sample20.csv` (seed 20261113) beside the store, plus `report.md`. Raw cache: `D:/RealityEngine/raw/nse_shp_xbrl_universe/` (27,307 gzipped XBRL, 0.28 GB per `tasks/DATA_INVENTORY.md`; still local for the controller to move to Drive).
### O19d. Deep factor rewards: sectors, companies, pairs, combinations (T-210, 14 Nov 2026)

`reality_engine/research/factor_deep.py` (tests `reality_engine/tests/test_factor_deep.py`, 15
passed) imports the T-207 engine unchanged and uses `factor_weights.build_panel_parquet()` to
deepen the reward question: per **sector group** the rewarded factors (T-207 rule reused), the
exposure pairs whose cross-sectional Spearman correlation averages |rho| >= 0.5 (0.7 = one
cluster), the pairs whose monthly ICs move together or oppositely, a Fama-MacBeth joint model per
sector and horizon with clustered twins reduced to their strongest member (coverage >= 80%, at most
8 regressors; a factor is "redundant" when its univariate reward is significant and the joint
Newey-West |t| < 1.5), every one of the 595 factor pairs tested as the IC of A inside the top
versus the bottom tercile of B (A is the earlier factor in `FACTORS` order, 20 names per tercile,
so a sector-month under 60 names is not tested; claimed only at NW |t| >= 2.5, Benjamini-Hochberg
10% over all pair x sector x horizon cells, and above the 95th percentile of 20 seeded within-date
permutations of B), and a per-sector sparse combination chosen by forward stepwise (max 6 factors,
add only on a trailing-IC gain >= 0.005, only data known at t) and scored walk-forward against the
T-207 EQUAL convention and the universe DYNAMIC set, with its own 20-permutation placebo. Per
company, a time-series rank IC of each factor over months realised by the last month-end, shrunk to
its sector's mean by empirical-Bayes weights (tau^2/(tau^2+s^2), `s^2` = sampling variance;
companies under 24 usable months are sector-only); gaps of |shrunk - prior| >= 0.10 are reported,
top 200 by months. A sector-KPI arm reads the seven pilot stores' `kpi_series` read-only, builds
level / YoY / change-in-YoY factors and runs the same IC and tercile tests at 6 and 12 months for
metrics carrying >= 8 companies in a sector group; every result from it is labelled method pilot.
`python -m reality_engine.research.factor_deep --out .tmp/t210` builds or reuses
`.tmp/t210/panel.parquet`, gates on the T-118 reproduction (< 0.005), then writes `sector_mode.csv`,
`sector_claims.csv`, `corr_exposure.csv`, `corr_ic.csv`, `corr_exposure_pairs.csv`,
`corr_ic_pairs.csv`, `univariate_sector.csv`, `fama_macbeth_sector.csv`, `redundancy.csv`,
`company_own_ic.csv`, `company_shrunk.csv`, `company_gaps.csv`, `interactions.csv`,
`interactions_null.csv`, `interaction_claims.csv`, `sparse_monthly.csv`, `sparse_summary.csv` (+
`_6m` / `_24m`), `placebo.csv`, `kpi_panel.csv`, `kpi_ic.csv`, `kpi_interactions.csv` and the
coverage tables. `--project` times one sector and prints the projection; `--placebo-runs 0` /
`--no-placebo` and `--skip-kpi` cut arms; `--sector-groups` filters sectors. To fit 16 GB laptops
without changing any statistic, `factor_weights.connect()` defaults to `memory_limit='2GB',
threads=2`, `build_panel_parquet()` queries `px_daily` in 400-entity batches (dropping DuckDB temp
tables per batch and closing DuckDB before loading fundamentals) and streams 2-year chunks to
`panel.parquet`, `_load_panel_slice()` reads only the 77 required columns and downcasts `*_z`
columns to `float32` (raw `FACTORS` and returns stay `float64`), and placebo permutations run and
are freed one at a time. Measured peak working set dropped from **3.70 GB** (baseline panel build)
to **0.64 GB** with `--rebuild-panel` (`0.60 min` panel build) and **0.41 GB** across the full
study reusing `panel.parquet` (`93.5 min` total: `2.1 min` sector ICs, `0.6 min`
correlations/FM/company ICs, `22.6 min` interactions + 20 permutations, `3.2 min` sparse
walk-forward, `64.8 min` sector + combination placebos, `0.2 min` KPI pilot). Results and design
are in `docs/research/T-210_factor_deep_study.md`.

### O19e. Capital-flow early-warning signals and the after-signal study (T-235, 22 Nov 2026)

`reality_engine/research/flow_signals.py` (tests `reality_engine/tests/test_flow_signals.py`, 16
passed) builds the dated `flow_signal(company, date_known, signal, direction, strength, detail)`
table from the truth snapshot: 22 fixed-threshold signals -- delivery spike (>=2x own
60-session median, NSE delivery only) and delivery trend, volume spike (>=3x the 200-session
mean, Rs 1cr value floor), insider and promoter-pledge 30-day clusters (NSE PIT rows,
promoter/director/KMP/relative only), institutional bulk/block net by named-party rule,
promoter q/q change at the filing date (snapshot `shp_index`), TTM bad/peak quarter at the
15:30 IST availability date, and FPI/MF/insurance q/q change from T-209's
`structured_universe.db` (2024-04+). Market signals become usable only on the next session;
filings follow the 15:30 rule; shareholding is never dated to its quarter end. Each
company/signal fires at most once per 30 sessions, and a shareholding filing is used only when
published within 120 days of its quarter end (both rules added by the stage-2 audit).
`python -m reality_engine.research.flow_signals --out .tmp/t235 --snapshot .tmp/t235/snap_ext.duckdb
--start 2010-01-01` writes `flow_signal.csv`: 129,298 signals over 3,379 companies,
2010-01-05..2026-11-03 (89,801 for 2019+; the fixed 2019+ table shrinks stage 1's 222,964).

`reality_engine/scripts/build_flow_snapshot.py` extends the truth prices to 2010: it reads
`mkt_nse_eq_daily` (2010-01..2021-10, ISIN null for 2010-2011 mapped by symbol window),
parses `corporate_actions` into split/bonus/rights/dividend factors (plus clean-ratio jumps
only above Rs 5, one per 120 days), splices the base snapshot's 2019+ adjusted series at its
per-entity cumulative factor, adds a BSE 500 TRI proxy rescaled to the Nifty 500 level on
2019-01-01, and unions the 2010-2018 deals and 2015-2018 insider rows. BSE 2010-2018 prices
are excluded (no ISIN on any row, and its delivery column is 24-42% exactly 100%). Output
3.28M NSE rows over 2,085 entities; only 1 of 1,736 spliced entities keeps a >2x seam jump.

`reality_engine/research/flow_events.py` measures each signal at 5/20/60/120/250 sessions
against the Nifty 500 TRI, 20 random dates for the same stock and year, and a second
20-seed null for the same stock, year and month (draws are a hash of company, signal, date,
seed and `PLACEBO_SALT`, so a rerun on the same events gives the same placebo; `cell_stats`
sorts ties by date, company, signal so the Newey-West t does not move with join order): n, n stocks, mean, median, hit rate,
Newey-West t with horizon-1 lags, Benjamini-Hochberg 10% over every return cell, a 20-event
cell floor and a per-horizon winsorisation at the pooled 1st/99th percentile. It also splits
by size tercile (market cap within the year), sector, year and the crossed phase (index vs
its 200-session mean x 12-month return sign, `phase_4`), reports the median peak horizon per
signal-year, runs the look-back from every +/-30% 60-session excess move and measures
same-direction pairs firing within 30 sessions (since 5 Dec 2026 the pair event is the later
firing, when the pair is knowable, either member may fire first, `entry_signal` names it, and a
30-session cooldown applies per company and pair). `python -m reality_engine.research.flow_events
--out .tmp/t235/full --signals .tmp/t235/full/flow_signal.csv --snapshot
.tmp/t235/snap_ext.duckdb --start 2010-01-01` (~5 min on Perfect_Machine, 127,411 events, 4,622 cells, 1,251 BH
passes) writes `after_signal.csv` (110 cells, `n_stocks`, `placebo_*_month`), `by_group.csv`
(3,072 cells including `phase_4`), `by_year.csv`, `lookback.csv`, `moves.csv`, `pairs.csv` and
`event_counts.csv`. Findings: `bad quarter` at 5 sessions is the one broad, regime-independent
effect (+1.16%, hit 64%); delivery trend down survives at 5/20 (+0.23/+0.73%); promoter/FPI
down are 0.4-1.2% five-session effects (promoter is dilution-shaped); delivery spike down is a
within-year timing artefact and volume spike up is a fade, per `docs/research/T-235_audit.md`.
Method, thresholds, per-year and per-phase tables, limits and the stage-1 record:
`docs/research/T-235_capital_flow.md` (section 10 is round 2). A 2010-2018 backfill needs only
`--start 2010-01-01` plus the extended snapshot. Section 11 of that doc (5 Dec 2026) re-cuts
the study to the FRAMEWORK evidence window (2021-2025, 2026 live, Rs 10 penny rule, 0.30% cost)
and fixes which flow signals the backtest harness uses: two vetoes, no long trigger yet.

### O20. v2 period engine (T-134, 9 Nov 2026)

`reality_engine/v2/periods.py` gives every v2 value an exact start/end (`period_row`, `fiscal_label`: Q2FY27,
H1FY27, 9MFY27, FY26, H2FY26, TTM to Q2FY27, a POINT day; March year end, `fy_end_month=12` for a December
company) and stores derived quarters, H2, TTM, YoY and QoQ as `fact` rows of kind `derived` with a `derivation`
row naming the formula and the input fact ids, so the answering model never subtracts or sums. `derive()` refuses a
period with conflicting current facts, never overwrites a reported figure (it writes `derived X vs reported Y` on
its `check_detail` instead), and `as_of` replays the facts known at a date. Rules, formula ids and the growth
definition convention are in `docs/V2_SCHEMA_CONTRACT.md` section 9; tests are
`reality_engine/tests/test_v2_periods.py`; the read-only store report is
`python -m reality_engine.v2.period_report --db <pilot3 store> [--symbol SYMBOL]`.

### O21. Rating rationales (T-139, 9 Nov 2026)

`python -m reality_engine.ingestion.rating_rationale_client --store D:/RealityEngine/p20/p20new.db --out .tmp/ratings_p20 [--since 2024-04-01] [--symbols HAVELLS,TITAN] [--max-per-agency 4]` fetches the public rating-rationale text for every company in the store. It stores text only (never the PDF/HTML): `<out>/<SYMBOL>/<AGENCY>_<YYYY-MM-DD>_<id>.txt` plus `<out>/index.csv` (symbol, agency, rating_date, url, instrument, rating, outlook, action, chars, sha256, fetched_at). A URL already in the index is skipped, so a rerun resumes; at most the latest 4 per company+agency since `--since`; one request/second/host with a browser User-Agent and backoff on 429/5xx. Tests: `reality_engine/tests/test_rating_rationale.py` (8 passed, no network).

`python -m reality_engine.ingestion.rating_rationale_load --src D:/RealityEngine/outside_doc/ratings_p20 --out .tmp/ratings.db` is step 2: it loads those texts into one small SQLite file that the `pilot3_ratings` MCP tool and `p3ask ratings` serve (the controller copies it to `D:/RealityEngine/outside_doc/ratings.db`; `REALITY_RATINGS_DB` names another build). Table `outside_doc` is exactly the `reality_engine/v2/schema_v2.sql` DDL (one row per text, the whole text verbatim in `text`); the columns it lacks are side tables: `rating_doc` (symbol, agency, rating_date, known_at, title, url), `rating_action` (instrument, rating, outlook, action, amount_crore, rating_date) and `rating_section` (section, text — verbatim, one row per key). `known_at` is the index `rating_date` and never earlier than the press-release date printed in the head of the text: the later wins. Sections are split on the printed headings (CARE `Rationale and key rating drivers`/`Key strengths`/`Key weaknesses`/`Rating sensitivities`/`Liquidity: Strong`; ICRA `Rationale`/`Key rating drivers and their description`/`Credit strengths`/`Credit challenges`/`Rating sensitivities`/`Liquidity position: Strong`; CRISIL `Detailed Rationale`/`Key Rating Drivers - Strengths|- Weaknesses`/`Rating sensitivity factors`/`Liquidity Superior`/`Outlook`); a wrapper heading with no body of its own is not stored. Instrument rows are read from the summary table above the first rationale heading; a text with no table (a CARE "Credit Update") keeps its `index.csv` row as the one action. Pilot20 run (9 Nov 2026): 41 texts (CARE 21, ICRA 13, CRISIL 7) for 10 companies -> 41 docs, 154 action rows (113 print an amount), 211 sections: every text has at least one action row and 40 of 41 split into sections (the CARE Credit Update has none). `python -m reality_engine.scripts.p3ask --db D:/RealityEngine/p20/p20new.db ratings symbol=HAVELLS as_of=2026-11-08` (with `REALITY_RATINGS_DB=.tmp/ratings.db`) returns the CARE AAA; Stable action with its sections. `plugins/reality-data/server/lookups_ratings.py` `ratings(symbol, as_of=None, agency=None, section=None, limit=20)` is point in time on `known_at`, returns `actions` (agency, rating_date, instrument, rating, outlook, action, amount_crore, known_at, url), `documents` with `sections` verbatim, and `latest_by_agency`; `section=triggers` is an alias for `sensitivities`; a company outside the store returns `found=false` with `available_symbols`. Tests: `python -m pytest -q reality_engine/tests/test_rating_rationale.py plugins/reality-data/tests/test_lookups_ratings.py` (19 passed). u8 + q12 run (9 Nov 2026, 23:59): the client saved 44 texts for 8 u8 companies and 53 for 10 q12 companies (`D:/RealityEngine/outside_doc/ratings_u8`, `ratings_q12`; India Ratings and Acuite still 0); the three folders are merged into `ratings_all` (one `index.csv`) and loaded as the live `ratings.db`: 138 docs, 592 action rows, 674 sections for 28 companies (the p20-only file is kept as `ratings_p20only_2026-11-09.db`). `p3ask --db D:/RealityEngine/u8/u8.db ratings symbol=CHOLAFIN as_of=2026-10-19` returns 6 actions (CARE AA+ Stable sub-debt reaffirmed 2026-08-12, known 2026-08-27).

Listing endpoints found (probed 2026-11-09), also written in the module docstring:
- CARE: `https://www.careratings.com/header/searchlistinsights?cinput=<name>` returns JSON (`CompanyName`, `CommonContent[].PDf`); PDF at `https://www.careratings.com/upload/CompanyFiles/PR/<PDf>`.
- CRISIL: `https://www.crisilratings.com/bin/crisil/listing/rating_sme_listing_service.json?cmd=RR&start=<n>&limit=<end>` returns JSON with one current release per rated entity (39,819 rows); `limit` is an end offset, not a page size. Doc: `https://www.crisil.com/mnt/winshare/Ratings/RatingList/RatingDocs/<ratingFileName>`.
- ICRA: `https://www.icra.in/Rating/AllRatingRationales?Keyword=<name>` returns HTML rows (date, title, Id); PDF at `https://www.icra.in/Rating/ShowRationalReportFilePdfViewer/<id>`.
- India Ratings: `https://www.indiaratings.co.in/home/GetSearchIssuerData_PressRelease_Research?searchKey=<name>&noOfShowEntry=20` returns JSON, but `/pressrelease/<id>` is an Angular shell that did not serve text on 9 Nov 2026, so nothing is saved yet.
- Acuite: `https://connect.acuite.in/liveratings?page=1` lists live ratings, but its company-search POST answers 405 and no pilot20 company is Acuite-rated.
- Brickwork: `PressRelease.aspx` is ASP.NET WebForms (`__VIEWSTATE` + `CompanytxtSearch` + `btnSearch` POST); no pilot20 company is Brickwork-rated, so it is not wired yet.
- Moody's and S&P need a login: their action is read from the exchange announcement and never fetched.

Pilot20 run (9 Nov 2026, `--since 2024-04-01`): 41 text files, 1.2 MB, all 10 companies covered — CARE 21, ICRA 13, CRISIL 7 (HDFCAMC by ICRA; Apollo Tyres, Asian Paints and Pidilite by CRISIL). The exchange rating announcements remain the source for Moody's/S&P and for the agency actions themselves.

### O22. v2 table store (T-132, 9 Nov 2026)

`reality_engine/v2/table_cells.py` reads the text layer of a deck or results page into `table_cell` rows (no model,
no OCR, no `pymupdf.find_tables`): rows from word y-centres, a table block from rows with two or more aligned
numbers, column anchors from the numbers' right edges, a header stack from the rows above the block (inside the
table's x-range, stopping at slide call-outs and prose, at most five rows, and carried onto a continuation page),
period headings assigned to their column groups, section labels ended by a new numbered row group, split numbers
and bracketed negatives merged, digit grouping checked, the scale read from the header, the line above the table or
the row label, and the period resolved from the column header and the filing date (wrapped dates, `Q1 25-26`,
`FY25-26`, `9M FY27`, `H1 26-27`, `Dec-24`, `Jun-26`, `YTD FY26`). Round 3 adds: a bare date header is the quarter
ending that day in a results P&L and a POINT on a balance-sheet page or a deck; a bare `9M` / `FY` takes its printed
FY range (`9M 25-26`) or the latest period ending before the filing date; a cell with no row label, no header or a
header that names no resolvable period is not stored; a per-share, count, ratio or own-unit row label keeps scale 1
(`unit_text` `inr_per_share` / `count` / `ratio` / `Rs`); a garbled header date (`30.011.2028`) is dropped, never
guessed; an `Inc/Dec` / `YoY` / `Growth` / `bps` column is stored with `period_id` NULL and
`method='text_layer;delta'`; and a label line printed under (or above) a row belongs to that row. Round 4 adds:
every header phrase is placed by x-position, never by order (and a block too short to sample every column takes the
printed date row as its columns), so a date line split onto a second y-row keeps its own column; `Year ended`, its
`Vear Ended` text-layer garble and `twelve months` are FY while only a bare date keeps the quarter rule; a
`Segment Assets` / `Segment Liabilities` / balance-sheet row is a POINT on the column date (or the end of a
`Q1 FY27` header); a per-tonne / per-unit / `ARPU` / `ARR` / `RevPAR` / `realisation` row keeps scale 1 and `Rs`; a
measure group row (`REVENUE | EBITDA | EBITDA MARGIN`) enters `col_header` as `measure=<text>`; and a garbled label
(`St`, `-------`, `CT2, Yes 529.40`) is not stored. Round 5 adds: `Six months` / `6 months` / `Half year` over a
date column is H1; a label's own currency and the scale word beside it beat the page unit (`ARPU US$` is USD scale 1,
`(US$ Mn)` USD million, `Revenue in ₹ Cr` Rs crore); a bare `as a % of NR` / `% of revenue` / `margin %` row under a
line item takes that item as its parent; a tall label joins the numbers sharing its top edge (the Coal India
`MCL ... CMPDIL` rows) and a canonical Roman numeral is a row number while `CIL` is a name; over 30% of a label's
letters in non-words keeps the cell and its value with `method='text_layer;garbled'`; a decimal tail cut off by the
text layer (`7,601.5` + `1`, `2,016` + `32`) merges back; and `As > on > 30.06.2025` is a POINT. `reality_engine/v2/build_cells.py` reads a pilot3
store read-only and writes `doc`, `period` and `table_cell` into `<out>/company/<ISIN>.db`, skipping a document whose
sha256 is already there:

```bash
python -m reality_engine.v2.build_cells --store <pilot3.db> --out <dir> [--since 2025-04-01] \
    [--types deck,results] [--symbols A,B]
```

The full 189-document pilot20 run (76 decks + 113 results, into a fresh `--out` directory, round 9 `.tmp/v2r9`)
wrote 77,105 cells in 122.2 s; 95.1% of cells carry a `period_id`, 86.3% a scale and 0.0% no header (round 8:
75,666 / 95.0% / 86.3% / 0.0%; round 7:
75,846 / 95.1% / 85.7% / 0.0%; round 6:
73,833 / 95.1% / 85.1% / 0.0%; round 5: 74,259 / 94.9% / 85.4% / 0.0%; round 4: 74,486 / 94.9% / 81.9% / 0.0%;
round 3: 75,394 / 95.0% / 78.4% / 0.0%; round 2: 88,941 / 64.6% / 71.9% / 6.1%; a cell with no label, no readable
label or no resolvable-period header is not stored). Round 9: deck 14,333 cells (round 7 13,995, round 8 13,540),
results 62,772. Methods: `text_layer` 71,355, `text_layer;garbled` 1,543, `text_layer;delta` 3,738,
`text_layer;junk_suspect` 388, `text_layer;delta;garbled` 73, `text_layer;garbled;junk_suspect` 8. `reality_engine/v2/cell_sample.py` draws the hand-grade
sample (`--store-dir <dir> --n 100 --type deck|results --seed 29 --out <csv>`; columns doc, page, label, header,
period_id, value_text, unit_text, scale, value, method and a 300-character page snippet). Wolf's own round-7 grade of
the first 30 cells of each seed-29 sample (`.tmp/f7_results.csv`, `.tmp/f7_deck.csv`): results 28/30, deck 26/30,
against 26/30 and 24/30 in round 6. Round 7 fixes, in the round-6 grade's class order: a bare `US$` unit cell keeps
its currency (USD, scale 1 on a per-unit row, never the page's Rs); a period header printed once over its measure
columns spreads over the group and the measure row is kept on either side of it (`measure=Revenue > Q1 FY27`); a
label whose box sits inside a tall figure box keeps its own figures (the Coal India ratio table's 2,752 / 3,052); a
header phrase holding two printed dates is split into two headers; a table title is not a column header, a mixed
`3 months ended | 6 months ended | Year ended` row is read as group spans, a block that yields no cell leaves its
rows to the block below and a cash-flow table's columns are ordered by the opening/closing cash cross-check; a `bps`
column is `bps` and `(MMT)` is `MMT`; an `ii)` / `ii,` marker starting mid-label begins its own printed row; and a
repeated sub-header over date columns becomes `dimension=<text>`. Round 8 restores the two rows an earlier round graded right: Coal India results p20's two-column
Key Financial Ratios table (a right-edge `Remarks` word no longer drops the date row, and the first figure
line takes the label printed over it) and Indhotel deck p33's `Less : Share of Non Controlling Interest` -96%
(a two-word `Var. vs FY24` column is no longer taken for a table title). Round 8 also fixes: a balance/level
row (net debt, borrowings, shareholders' equity, market cap, cash level, coverage, AUM) is a POINT at the
column date while a flow stays the column's period, and a page titled '... as of and for the quarter ended'
is not a balance sheet; a one-cell measure section at the left (`1. Segment Revenue`) and a table title
(`Revenue Analysis`) enter `col_header` as `measure=`; the nearest table/segment title above the stack is
the parent of every row; `Q 2` / `H 1` are period words and a short row keeps its printed x-alignment;
`in 000's` is scale 1000, a bare `Bn` on population/coverage is a count, `(400` + `bps)` is -400 bps and a
decimal-free figure at least 50x both column neighbours is `;junk_suspect` with the value NULL; a label up to
6 points above its figures pairs with that row; and a label gluing two ratio names keeps the row printed
second. Round 9 fixes the round-8 grade and replay classes: a FLOW word inside a label (return, turnover, gain,
loss, margin, income, expense, restatement) now beats a balance word (equity, investments, inventory, cash), so
Bharti's ROE, Titan's inventory turnover and the OCI/FX/Restatement rows keep their printed quarter/half/year,
while operating counts (customer base, towers, co-locations) and balance ratios (debt to working capital, current
ratio, book value) are points; `measure=` comes only from header rows over the columns, never from a row label
(`INCOME`, `Revenue from operations`, `1. Segment Revenue`) - the HDFC AMC results p6 keeps all five columns (91
cells, round 8: 46); on a `Key Financial Ratios` page a 30-September column is H1 and a 31-March column FY (Coal
India p20's Net Profit Margin 22% is H1), a remarks column is neither a header nor a parent; group headings name a
RUN of columns split at the midpoint between headings and a sub-header (`Coal | Other Dry | '000 TEUs | MMT`)
refines only its group run, so Adani's p49/p61 year sequences map by position and its p33/p42/p43 port-volume
tables keep 247 cells each with `dimension=` parents and MMT / '000-TEU units; a bullet, letterhead, title fragment
(`th`), remarks column or boxed side figure is no row's parent, `Page 13 of 59` is never a value, and a split
restatement label keeps `Regrouped Employee Benefits Expense`. The replay gate over every row graded right in
r5-r8 (136 rows, matched on doc + page + value) is 136 kept / 0 lost in `.tmp/v2r9/replay.csv`; the seed-37 grades
are ungraded in `.tmp/f9_results.csv` / `.tmp/f9_deck.csv`. Rules a-j, the measured table, the remaining misses and the tests
(`reality_engine/tests/test_v2_table_cells.py`, 85 in the three v2 test files) are in
`docs/V2_SCHEMA_CONTRACT.md` section 10. Merged 10 Nov 09:45 after the independent Opus grade (seed 37 rows 50-79: results 21/30 strict, deck 22/30; replay 136/136 verified by script; grades `D:/RealityEngine/v2/review/T-132_r9_opus_grades.csv`). The round-9 store is kept read-only at `D:/RealityEngine/v2/p20_r9`; every round's samples (f5-f9), `replay_r9.py` and `replay_r9.csv` are in `D:/RealityEngine/v2/review/samples` (the worktrees are removed).

### O25. Embedding bake-off and semantic search (T-154, 9 Nov 2026)

- `tasks/v2/T-154_bakeoff.py` compared local embedders on 139 pilot20 questions over 16,457 pages (results in
  `D:/RealityEngine/p20/t154/run_*.json`): on the 1050 Ti FinModernBERT recall@20 48.9% and bge-m3 43.2% at ~4 pages/s,
  bge-small 30.9% at 38 pages/s. `tasks/v2/T-154_npu_prep.py` fixes input shapes and FP16 so the HP NPU runs bge-small
  (17.6 pages/s, same recall; int8 breaks recall). Owner stopped further comparisons (9 Nov).
- Production index: Nemotron 8B on DeepInfra via `reality_engine/pilot3/embed_test.py embed` into `<store>/embed/`
  (pilot20: 14,376 + 200 pages, ~$0.48; `embed --since 2024-04-01 --all-types` takes every doc type, announcements
  too, for a one-company store: AUROPHARMA 2,595 pages, dry run ~$0.08, T-191), served by `pilot3_semantic` (`plugins/reality-data/server/lookups_semantic.py`,
  README). Re-ask results: `reports/2026-11-09_t154_p20_semantic_reask.xlsx`; Owner: semantic stays, alongside the table store.

### O24. v8.1 label dictionary: one metric per printed label, per sector family (T-133, v8.1 10 Nov 2026)

`reality_engine/v2/label_map.py` reads every `table_cell.row_label` of a v2 cells store and the `kpi_series` of the
pilot3 stores, normalises the label, and proposes one metric per `(label, sector_family)` by **whole-label**
matching (T-133 v8). The phrases it matches are the yaml entries in `reality_engine/pilot3/lexicon/` (the
cross-company statement lines are `reality_engine/pilot3/lexicon/common.yaml`; the common financial lines are
`label_map.EXTRA_COMMON`; the hotel measures `ARR`/`Occupancy` are the new `hotels.yaml`): the normalised label must
equal a lexicon phrase whole, so "Operating Free Cash Flow (EBITDA - Capex)" is
`operating_free_cash_flow[basis=ebitda]`, not `capex`. Before matching, OCR spellings already
seen in the cells are repaired through an explicit table (`liabi6ties`/`liabiities` -> `liabilities`, `seoment` ->
`segment`, `lncome` -> `income`), a word OCR split across spaces is rejoined when the concatenation is a known
word (`Total Com pre hensive Income` -> `total comprehensive income`, `Own ers` -> `owners`), and a **known section
name is repaired by edit distance after its spaces are removed** (`segment liabilties`, `segment l iabifties` ->
`segment liabilities`), never by adding spellings; a section printed without its `>` separator
(`Segment Results a) Switchgears` -> `segment results > switchgears`) still owns the member after it. A label
still garbled (a digit/letter swap, or **v8** a share of its words that are OCR damage: a word out of the
lexicon + corpus vocabulary and within edit distance 2 of a word in it) is
`status='rejected'` with `rule='garbled'`, never a proposal; the corpus vocabulary is every word the cells print
in two or more documents (`set_corpus_vocabulary`), so `CRAR (standalone)`, `purchase of treasury shares` and
`optic fibre network r kms` queue instead of being rejected while `iopening balance` and `gpwis mmt` stay rejected.
**v8.1** adds pilot3's `en_vocab.txt` ordinary-English list to that vocabulary, so `revenue from golf course
operations`, `west coast volume mmt share`, `personal care`, `others` and `rail container volume teus` queue; a
token shorter than five letters is not damage on edit distance alone (a three-letter token counts only one edit
from a statement-line word: `lax` for `tax`), the split word `con sumed` rejoins to `consumed`, and the review's
OCR measure forms are repaired (`totalexpenses` -> `total expenses`, `lialrilities` -> `liabilities`,
`jnvesunents` -> `investments`, `lnve.1otmc11ts` -> `investments`, `Divider) el received` -> `dividend received`).
A label with a clean numeric cell in **two
periods of one document** (v7) or in two or more documents is **not** garbled, so `krishnapatnam`, `lighting and
fixtures`, `Order Book - 31 Mar26` and `Real Estate` are proposed, though **v8** a trusted label still has to look
like a word (a token one edit from a dictionary word is damage: `lax` for `tax`); a one-edit typo is repaired
(`Provisiuns` -> `provisions`), a trailing footnote digit is not junk (`ebitdaal1` -> `ebitdaal`), and only a label
whose unmatched bracket ends it (`(Excl.`) is rejected as truncated. **v7 over-rejection:** a label whose only damage is a digit
glued into one token is readable when the rest of it is a dictionary line (`0ther expenses`, `1c1 provisions`,
`total rrabi6ties`, `lec1se liabilities`), so it queues instead of being rejected; the OCR fixer never corrects a
token the dictionary holds (`consumer` stays `consumer`, never `consumed`), and a trailing date is a column
reference, not part of the metric. A `kpi_series` seed is used only when its own label
passes that rule and the lexicon does not disagree (v6: a `total revenue(s)` seed may say either `revenue` or
`total_income`, because the table decides); qualifiers (pre/post tax, incl/excl lease or acceptances, `LFL`, a
`net of tax & NCI` attribution, a definition bracket's basis) go into `dimension`, and an "excluding access charges
and licence fee" list becomes `excl=access_charges,cogs,licence_fee,...` on the base metric (the exclusion changes
the meaning); `pre_tax` on `pbt` and `post_tax` on `pat` are dropped because they restate the metric, while
`return on equity` keeps them. A **member** row is `from_header` with the member as its dimension only with cell
evidence: its own column headers carry `measure=`, it sits under a segment/container parent, or it is a known
entity name; a statement line (a line-item/measure/heading word, or a label used as a section parent in its own
table) is never a member and goes to the queue. **v7 `from_header`:** a parent that names the measure owns its
child (`Share of profit of: > Associate and joint venture`), a child under a cash-flow
movement/adjustment parent is `change_in_*` (or queues), never a member, a one-letter child is a parsing fragment,
`ARR (LFL)`/`Occupancy % (LFL)`/`Cheques, draft on hand` are measures, not members, and a `Total ...` row whose
qualifier is OCR damage is the section total. **v8:** a weak member leaf with no word the vocabulary or the corpus
knows queues instead of becoming `from_header` (`Receivables > Jnvesunents`, `Ddutcd`), while a measure header, an
entity name, a container parent or the two-document evidence still carries a real name (`JVs > AICTPL (CT-3), JV
with MSC`); the parent's own wording decides an attribution row (`... attributable to > Owners oftl1c Parent
Company`), a TCI total that names no owner stays the total, a period note under a measure is the measure (`[b)
Deferred Tax > Period/ Year`), and an OCR-split "profit from segments ..." parent owns its member. **v8.1:** a
reporting-basis word (`conso`, `consol`) is a heading, never a member; an OCR-near measure leaf maps to the measure
(`Receivables > Jnvesunents` is `investments`, `Divider el received` is `dividend_received`, `Trade lialrilities`
queues); `All-India container` (market share) and `Cargo (MMT)` (volume) are measures, not members; `Food and
Beverages Consumed` under `Expenses` is a cost line, not `total_expenses`; a TCI leaf under an OCI parent is
`total_comprehensive_income_attributable`; and one OCR-merged Other-Equity+EPS row queues (the EPS guard reads `EPS`
in any case). A **measure parent** (`Revenue in`, `Segment Sales`, `Segment Results`,
`Profit from segments`) owns
its child as a member (`revenue in > logistics` is `segment_revenue[logistics]`), while a leaf that is itself a
common metric (CWIP, basic/diluted EPS) keeps its own line over the section and over `from_header`. The cell's
`section > label` parent separates the lines printed in two statements ("interest received" in the cash flow vs
the P&L, profit/non-controlling-interest attribution, "owners of the parent" vs equity); a bare ratio row ("as a
% of NR") carries the line above it in the dimension (`base=contribution` / `base=a_and_p_spend` /
`base=other_sga`); a generated `_pct` name comes from the base metric already mapped for the leaf, never a slug of
the raw text, and a parent's metric is not applied to a leaf that names a metric of a different kind. A key that
carries two meanings (the OCR "items not to be reclassified" section holding both profit and OCI attributable)
queues with no metric. **v6 flow/stock:** a cash-flow "Adjustments for increase/decrease in operating
assets/liabilities" row is `change_in_trade_receivables`/`change_in_trade_payables`/`changes_in_inventories`,
never the balance-sheet stock id; a P&L `Attributable to` parent routes NCI/owners to `profit_attributable`, an
OCI parent to `other_comprehensive_income`, a total-comprehensive parent to
`total_comprehensive_income_attributable` with `attribution=`, and only `Equity > Non-controlling interests` is
the stock `non_controlling_interest`; the parent is part of the key. Junk and heading labels
(`Particulars`, `Less`, `otal`), a sentence fragment ending in an auxiliary verb ("The Parent Company has"), a
one-edit OCR heading (`Particulats`) and a heading row whose cells are all dash/blank (`Current assets` with only
"-" at Apollo) are `status='rejected'` with `rule='heading'`; the same `Current assets` label with numbers stays
the table's total, so the rejection is per family. `unit_kind` comes from `metric_def` when the lexicon states it
(`pcr_stage3` pct, `production_kt`/`volume` tonnes, `employees` count), else from the metric's own quantity word
(`population_covered` count, `total_gbs_on_network` data, `debtors_turnover` x), else from the majority unit of
**that label's numeric** cells (`%` -> pct, `count` -> count, `kt`/`tonne` -> tonnes, `x`/`days`, `MW`/`GW` ->
power, currency -> money); only a currency unit gives money, an unknown or tied unit is NULL, a `from_header` row
is NULL because its header carries the measure and unit (a member with 20-26% margin cells is not a money row), a
currency line (`Unallocable Expenses`) keeps money, and a money figure's currency still comes from the cell, never
the map. **v8:** the label's own unit word wins over the definition (`(Excl. Other Qty.(In Mill. Te)` ->
`volume` tonnes, `Total Minutes on Network` -> count, `Current Ratio` -> x; `Proposal.unit_kind`), and a sales row
printed in tonnes is `sales_volume`, not money. `revenue` is the one canonical revenue id (`revenue_from_operations` is a synonym), `net profit before
tax` is `pbt`, the pre-tax `cash generated from operations` is separate from the post-tax `net cash ... operating
activities` (`cash_flow_from_operations`), `total income` is `total_income`, a printed `net cash` is its own
`net_cash` (the sign is the printed one; never negative `net_debt`), and a bare `working capital` is the
`working_capital` balance, not the days KPI. **v6/v7 table total:**
`total revenue(s)` is table-dependent - `total_income` only when the same table's `revenue` + `other_income`
cells add up to the total (IHCL 2,425 + 62 = 2,487), otherwise `revenue` (Bharti's "Total revenues" 494,626 Rs mn
is the segment-revenue sum); percent columns are not proof, the family row carries the proven answer, and each
cell carries its own table's answer. A unit suffix is never stripped into a broader metric (`EBITDA/ton` and
`EBITDA/tonne $/tonne` stay `ebitda_per_tonne`, `CASA %` is `casa_ratio`). A raw `%` label is a margin, never the money line: `PBT %` is `pbt_margin`, `EBIT %` is
`ebit_margin`, with `unit_kind='pct'` and the suffix kept in the key. `Others` stays a dimension member and only
the segment total is at the empty dimension; a split-header leaf ("before finance costs and taxes") is the total; a
child that names a statement total (`total comprehensive income ...`, `total liabilities`) is routed by its own
wording; and a quantity row or a sub-line under "comprising of" queues instead of `from_header`. **The live
extraction path of `reality_engine/pilot3/kpi.py` stays on `label_matches` + `_own_row_hits` (v7), but v8 corrects
v7's claim that the lexicon edits do not reach it:** `label_matches` reads every yaml, so v8's exclusions sit in the
label pattern itself (`net cash(?! ... generated|from|used|operating|...)`, `\barr\b`, a `margin` lookbehind on
`revenue from operations?`, the anchored `working capital`/`total equity and liabilities` lines, the
`dividend income` / `dividend received` split); `_own_row_hits` drops a shorter hit that starts where a longer whole
label starts, so the per-tower and S&M rows replace the junk `revenue` row. **v8.1** makes a `section > leaf` row the
leaf's row (`_own_row_hits(hit, label)`): a leaf hit must start the leaf (a numbering mark or a filler word such as
`Total` may precede it), a leaf that is another line owns the value (`Dividend income > Finance costs` is
`finance_cost`), and the section phrase survives only before a member leaf (`Segment Liabilities > APMEA`) or a
bracketed note leaf, so the 23 `Dividend income > <line>` cells and the `As a % of Total revenues > EBITDA` margin
rows no longer store the section's money metric. The gate is `D:/RealityEngine/v2/review/label_map_v81/live_kpi_ab.py`: the live matcher
over the distinct `table_v1` labels of the five stores (22,005 rows) and the p20_r4 cells (59,326 numeric cells),
`main`'s lexicon vs the branch's and v8 vs v8.1, every metric moving more than 10 rows or cells right-added or
junk-removed; output `D:/RealityEngine/v2/review/label_map_v81/live_kpi_ab.md` passes (rule 10 of the schema contract). The v8.1
ledger: the lexicon adds 36 right `net_debt_to_ebitda` stored rows (SRF's `Net Debt to EBIDTA`) and nothing else;
against v8 the leaf rule adds 298 right `operating_free_cash_flow` cells (the OFCF lines v8 stored as `capex`) and
removes 23 `dividend_income` junk cells, 4 `total_income` junk cells, 177 EBITDA-margin cells (`As a % of Total
revenues > EBITDA`), 124 PAT-margin cells and 15 `revenue` cells (4 of them right, `Revenue in Rs Cr > Total` -
under 10); no stored row is lost. The whole-label
rule (`row_label_hits`/`label_text`) remains the **dry-run diagnostic** the label map measures (`seed_changes.csv`,
`D:/RealityEngine/v2/review/label_map_v81/seed_changes.csv`), not what the live build stores. The company family comes from the same
`company_industry` ->
`sector_map.yaml` path as `make_profile`. It writes `label_map.db` (`label_map` + `metric_def`, every row
`status='queue'` or `'rejected'`), `review_<family>.csv` (with `rule`, `confidence` and `status`), `coverage.txt`,
`rejected_seeds.csv`, `seed_changes.csv` (the read-only dry run of the new rule over the `table_v1` `kpi_series`
rows), `sample_seed61.csv` (200 proposed rows, seed 61, ungraded, for Opus) and `rejected_seed61.csv` (40 labels
that stay rejected, seeded, ungraded); `--replay <grade.csv>` (repeatable) also writes the grade replay:

```bash
python -m reality_engine.v2.label_map --cells-dir <v2 store dir> \
    --kpi-db <pilot3 db> [--kpi-db <pilot3 db> ...] --out <dir>
```

`metric_def` says whether a metric is a `flow` (the only additive kind), `stock`, `ratio`, `per_share`, `count` or
`price`, so the period engine sums only flows. The sector map carries 27 families and all 63 company rows of
`pilot10`, `p20`, `u8` and `q12` have one; 53 of the 191 basic industries stay `unknown` (T-214, 15 Nov 2026) and no
pilot company uses any of them (the five-store build also reads `n10`, whose `BALRAMCHIN` and `ICICIGI` rows still
come out `unknown`).
The v8.1 build on `D:/RealityEngine/v2/p20_r4` and the five `kpi_series` stores proposed 2,020 mappings
(rule 1 match 709, seed 485, member 231, qualifier 30, context 541, table total 22, label unit 2) and 236 metric
definitions (the new `net_revenue`, Bharti's net-of-access line); 71.2% of the 59,326 numeric table rows map to a
metric, 617 rows are rejected as junk/heading/garbled (290 rejected labels, 57 garbled over 105 cells; v8: 42,341
mapped / 71.4%, 882 rejected cells and 431 labels, 197 garbled over 397 cells - the English-vocabulary rule removes
332 rejections), and 99.7%
of the rows are mapped or queued. `ports_logistics` is the only family below the 60% per-family line (59.2%, v8
60.1%); the stop rule (below 60% **overall** coverage) was not hit. The v8.1 seed dry run (sector-aware: each row's
company row is resolved to its family exactly as the build does) changes 3,230 of 22,005 `table_v1` rows in 34
pairs; the live A/B is `D:/RealityEngine/v2/review/label_map_v81/live_kpi_ab.md` (below).
Opus's grades replay with the v8.1 rule and **zero lost right rows over six files**: seed-31 139/139, seed-37
170/170, seed-41 177/177, seed-43 180/180, seed-47 181/181 and seed-53 184/184, with 32/13/4/5/8/9 wrong rows
changed, 9/12/14/12/6/6 unchanged and 20/5/5/3/5/1 still unmapped (a wrong row that stays NULL is not counted as
fixed). The right rows whose answer changed but stayed right and every changed wrong row with its reason are in
the per-row CSVs `grade_replay_seed31.csv` ... `grade_replay_seed53.csv` in `D:/RealityEngine/v2/review/label_map_v81`.
Tests: `python -m pytest -q reality_engine/tests/test_v2_label_map.py` (73 passed, one per v8.1 step included) and
the `row_label_hits` cases in `reality_engine/tests/test_pilot3_kpi.py` (108 passed, 6 errors only because
pytest's `tmp_path` is denied in this dsh sandbox). The measured table, every rule and the
output columns are in `docs/V2_SCHEMA_CONTRACT.md` section 11.

## 3. Ticket tracker

One board for the sessions and the workers (a worker's brief carries only its own row):
`tasks/TASKS.md` (open rows, one per line, kept in its section) and `tasks/TASKS_DONE.md` (closed
rows). The id is the maximum across both files plus one, allocated under the `.tmp/task_board.lock`
file lock (`file_lock`, one lock around the re-read and the write, so two `add`s never share an id).

Storage (10 Nov 2026 rework): the pipe-separated line in `TASKS.md`/`TASKS_DONE.md` is unchanged, and
the new fields live in a sidecar, `tasks/tickets.jsonl`, one JSON object per ticket (why, close_when,
owner, links, history). `TASKS.md` is regenerated from the sidecar after every write; when the sidecar
is absent the two markdown files are read as before, so existing boards, the hooks, `doc_gate` and
`load_context.py` keep working and old rows simply have empty why/close_when (lint reports them).
Chosen over rewriting the rows as blocks because every existing reader (the hook lint, the card, the
report, the worker start gate) already parses the line format, and a line-diffable JSONL keeps the
history without bloating the 150-line `TASKS.md` cap.

```bash
python -m reality_engine.scripts.task_board card        # <= 600 characters; load_context.py prints it
python -m reality_engine.scripts.task_board list [--section Data] [--status DOING]
python -m reality_engine.scripts.task_board add --section Data --title "..." \
    --why "the failure or request that opened it, with date and source" \
    --close-when "the check that closes it" --accept "python -m pytest ... -q" [--links a,b]
python -m reality_engine.scripts.task_board set T-014 DOING Wolf --reason "why it moved"
python -m reality_engine.scripts.task_board done T-014  # runs `accept:`; a failure keeps the row open
python -m reality_engine.scripts.task_board close T-014 --merged <commit>  # merged work, no re-run
python -m reality_engine.scripts.task_board drop T-014 "reason"
python -m reality_engine.scripts.task_board export tasks.xlsx
python -m reality_engine.scripts.task_board lint
```

`add` requires a `why` of at least 30 characters and a `close_when`; a pipeline-separated field is
refused, and so is a title that reads as a rule ("always", "never", "every worker must"): those go
through `ruling add`. `accept` must be a runnable command (a `python`/`pytest`/`make`/`sh` command;
every named `.py` file must exist) or `Owner: <what he approves>`. `done` runs the command (with a
timeout; the last 20 lines are printed on failure) and moves the row to `TASKS_DONE.md` with HEAD's
short hash; a `Owner: ...` accept needs `done <id> --owner`. `close --merged` records the merge
commit instead of re-running the accept. `set` records each status change in the JSONL history with
the `--reason` (default "status changed"). `drop` needs its reason. `lint` reports malformed rows, an
id in both files, a DONE/DROPPED row in the live file, a done row with no commit hash, a dropped row
with no reason, a missing/short `why`, a missing `close_when`, an accept that cannot run, a rule-like
title, a DOING owner with no activity for 24 h, and an OPEN row idle for 7 days.

Permissions (`.claude/settings.json`, Owner 9 Nov 2026): Claude asks only before deleting `tasks/STATE.md`,
`tasks/TASKS.md` or `tasks/TASKS_DONE.md`; editing them is fine, and worktrees, branches and other files are Claude's call.
`done <id> --owner` no longer prompts. Read denies (`.tmp/`, `plugins/dsh-worker/runtime/`, `tasks/archive/`,
`D:/Owner_Private`) stay.

Two gates enforce it, on `main` only; `python reality_engine/scripts/doc_gate.py --install` writes
both hooks:

- `.git/hooks/pre-commit` lints the board whenever either tracker file is staged (structural defects only: `lint_problems(include_advisory=False)` in `doc_gate.tracker_problem`; missing why/close_when, non-runnable accepts, rule-like titles and stale rows are advisory, listed by `task_board lint`, never blocking, so legacy rows can be backfilled gradually), and keeps
  `tasks/TASKS.md` at 150 lines or fewer.
- `.git/hooks/commit-msg` refuses a message whose `T-<digits>` are all absent from both tracker files, or that names none and has no
  `No-ticket: <reason>` line. `merge_worker` puts the brief's ticket into the merge commit; it does
  not close it.

Session start is a hook, not prompt text (T-125). `reality_engine/scripts/load_context.py` prints
`tasks/RULINGS.md` whole and never cuts a ruling. STATE's `## Now` and `## Next action` follow whole;
its other sections, the ticket card and the recent decision headings are added only while the output
stays under the hook's 9,800-character limit, and a dropped section is named by the closing
`More state: project_state() tool or tasks/STATE.md` line. When RULINGS.md is over its
8,000-character budget the hook's first line is `RULINGS.md is N chars over its 8,000 budget: Opus
must shorten it`, and every ruling still prints. `reality_engine/scripts/project_context.py` serves
the same text on demand: the reality-data tools `project_rules(topic=None)` (the section index, or
every bullet containing all of a topic's 3+ letter words, returned whole) and `project_state()` (the
sections above, with `## Now` and `## Next action` whole, plus the ticket card). `doc_gate.py` also
refuses a staged `tasks/STATE.md` over 4,000 characters or `tasks/RULINGS.md` over 8,000
(`CHAR_LIMITS`, rule `start_files`): 40 STATE lines were still 33.6k characters.

**Worker-branch and test gates (T-127, 8 Nov 2026).** `doc_gate.check()` gained the keywords
`merge_branch` and `added` (the staged diff); `main()` fills them and nothing else needs them.
On a merge into `main`, `dsh_merge_branch()` asks `git rev-parse MERGE_HEAD` then
`git for-each-ref --points-at <sha> refs/heads/dsh`, so a hand merge with `--no-ff --no-commit`
and a custom message is still caught: the merge is refused (gate rule `worker_review`) unless
`tasks/efficiency/worker_reviews.jsonl` has a row whose `id` is that `<job_id>` (the staged copy
when the file is staged, else the working file; a bad JSON line is skipped, an unreadable file
refuses with the reason instead of raising). The same merge is refused (gate rule `merge_tests`)
when staged `.py` files outside `tests/`, `reality_engine/tests/` and `plugins/*/tests/` change
and the staged diff adds a top-level `def` while no test file is staged; a pure fix adds none.
Both are logged to the rule ledger under their gate names. Tests:
`reality_engine/tests/test_doc_gate.py`.

**Store diff before a merge (T-201, 12 Nov 2026).** A branch that changes extractor, store or lookup code is diffed
against `main` on copies with one command, never rebuilt by hand:

```bash
python -m reality_engine.scripts.store_diff --store D:\RealityEngine\pilot10\pilot10.db \
  --profile tasks\night_loop\pilot10_profile.json --parts transcripts,kpi,guidance,ratios \
  --base main --head <branch|worktree path> --out .tmp\store_diff_<ticket> [--golden rows.csv] [--target pilot10]
```

It copies the source twice (`<out>/base.db`, `<out>/head.db`; checkpointed, `journal_mode=DELETE`, the source is
never opened for writing), rebuilds each named part with that side's own code (`git worktree add --detach` for a ref;
a directory path is used as-is; hidden subprocesses, no shell, each result's exit code and seconds recorded), and
diffs every table both copies hold by a key per table (`KEYS` in the module): `kpi_series` keeps its value/doc/page
key and compares `fiscal_period` (the T-192 round-4 relabel), `guidance` keys on the target and compares `entity` and
served state, `ratio_panel` keys on symbol/metric/period/basis and compares `value`, `transcript_statement` keys on
doc/page/seq and compares `call_period`; a table with no spec is compared as whole rows by hash. `row_check` /
`row_check_fail` are not row-diffed (their ids point at rows a rebuild renumbers); their serving effect is: a
guidance row whose `entity` now names a subsidiary, or one a quarantine verdict hides, is reported as **no longer
served**. `<out>/STORE_DIFF.md` and `<out>/store_diff.json` carry the counts per table and symbol and 10 sampled
changed rows with page and quote. The run exits 1 on a gate: a part that fails on head but not on base; a `--golden`
CSV row (`table,<key columns>,value`) lost or changed; a table above `--max-churn` (default 2%) in a store other than
`--target`. Sanity on a `pilot10.db` copy, `--base main --head main --parts guidance`: 30 tables, 0 changes, 0 gates,
38.2 s total (copies 0.5/0.6 s, guidance 13.8/12.3 s). Test `reality_engine/tests/test_store_diff.py` (6 tests,
fixture stores and a fake builder; no real store, no git).

**Fast fix loop (T-233, 21 Nov 2026).** A fix round is scoped to what broke, not a rebuild of all 91 stores:
`--only <selector.json>` on `reality_engine/v2/observations.py` (with `--recheck`, or a page re-read), on
`reality_engine/research/filing_events.py`, and on `reality_engine/research/driver_claims.py --repair`. The selector
(`reality_engine/research/selector.py`) names `stores` / `doc_keys` (prefixes accepted) / `pages` and/or one SQL
`where` predicate over the output row; `--baseline <old.db>` copies that DB to `--out` and replaces only the selected
rows/pages/documents, so everything else stays byte-identical. `python -m reality_engine.scripts.regress <pipeline>
--db <copy> [--baseline <old.db>]` then matches the DB against the hand-graded golden sets in
`reality_engine/tests/golden/` (181 observations lines incl. 11 visual-audit page predicates, 146 claims, 69 events;
keys are content, never DB ids) and prints still right / fixed / still wrong / changed / newly broken / gone, plus the
global diff versus the baseline. It is model-free and takes 0.01-0.2 s; it exits 1 only when a RIGHT row vanished,
changed a graded field or lost `verified`. Full loop and counts: `docs/FIX_LOOP.md`. Tests
`reality_engine/tests/test_regress.py`.

**Ruling intake (T-127).** `python -m reality_engine.scripts.ruling add --section "<section>"
--text "<rule>" [--check "<gate tag>"] [--ticket-title "<gate to build>"]` appends
`- <rule> [check: <tag>]` as the last bullet of that `## ` section of `tasks/RULINGS.md`, refuses
without writing when the file would pass 8,000 characters or 40 lines (printing by how much),
opens a `Workspace` ticket through `task_board.add` when no `--check` is given (`accept:
Owner: standing_rules.xlsx shows a code gate for it`, `why: ruling add on <date>: ...`,
`close_when: standing_rules.xlsx shows a code gate for it`, `from: ruling intake`), and rewrites the
standing-rules sheet (a locked xlsx prints a warning, never a failed ruling). `ruling list`
prints the bullet count per section and the characters and lines left. The T-127 gate tags
registered in `standing_rules_report.CODE_GATES` are `worker_review`, `merge_tests` and
`code_worker_limit`. Test `reality_engine/tests/test_ruling.py`.

A worker brief carries `Ticket: T-014` or `No-ticket: <reason>`; a T-number absent from the main
checkout's `tasks/TASKS.md` is refused as `ticket_unknown`, and the brief then carries that one row.
The start gate is `plugins/dsh-worker/server/core.py` (the refusal and the row attached to the
brief) with its field check in `plugins/dsh-worker/server/context_pack.py`, and the tool description
in `plugins/dsh-worker/server/plugin_server.py` states the same field.
`reality_engine/scripts/context_guard.py` (the PostToolUse hook that asked Claude to wrap up at 400,000 tokens)
is unregistered since 9 Nov 2026: Owner removed the session-length limit; sessions keep done/pending notes in
`tasks/STATE.md` instead.

## 4. Rule and chain-of-command ledger (T-042)

Every gate pass or block is one JSON line in `tasks/efficiency/rule_events.jsonl`
(gitignored, created on demand); `$DSH_RULE_EVENTS` overrides the path.

- `reality_engine/scripts/doc_gate.py` logs one event per pre-commit run on `main` (rule
  `doc_gate`, or `start_files` when a line or character limit is the block) and one per commit-msg run
  (rule `ticket`, carrying the commit's short subject).
- `plugins/dsh-worker/server/core.py` logs every start refusal: `permission_required` and
  `permission_invalid` (`start_gate_permission`), `brief_incomplete` (`start_gate_brief`),
  `ticket_unknown` (`ticket`), `peak_hours` / `peak_hours_imminent` (`start_gate_peak`), and
  `code_worker_limit` (`start_gate_limit`, a third code worker; T-127).

`log_event` never raises into the caller, so a full or unwritable log cannot change a gate's
answer.

Daily report (reads existing records only, no model call):

```bash
python -m reality_engine.scripts.rule_ledger report --since 2026-11-01 --out .tmp/rule_ledger.xlsx
```

Sheets: `Rules` (one row per bullet in `tasks/RULINGS.md`: how enforced, passed, blocked,
sidelined with up to 3 examples, and a state of `enforced`, `followed unenforced`,
`sidelined` or `not measured`); `Workers` (budget parsed from the brief's `Budget:` line,
actual calls from `result.md.events.jsonl`, the worker's own reported counts, over-budget
flags, code-intel calls (history: the column stays for runs before 4 Nov 2026 and is 0 after), outcome, finish-to-merge hours); `Chain of command` (per day,
worker-branch merges against direct commits on `main`, `.py` and other lines, the direct
commits that changed code, and possible `--no-verify` bypasses dated after the log began);
`Efficiency` (the FIX_TRACKER rates from `tool_usage_report.metrics`, not recomputed); and
`Notes` (state and bypass definitions).

A `[check: X]` rule counts as enforced only when X is wired to this ledger (`doc_gate`,
`start gate`, `commit-msg`). `HP work runs headless` names `[check: test_hp_headless]`, which
is `reality_engine/tests/test_hp_headless.py`; it writes no events here, so the report states
`not measured` for it. Every report run re-checks two measured budgets: jobs
`20261101T210210Z-521b20a9` (90 total, 20 before the first edit) and
`20261101T205730Z-172d7dec` (45, 12). Test:
`python -m pytest reality_engine/tests/test_rule_ledger.py reality_engine/tests/test_doc_gate.py -q`.

A unit comes from the table's own note, else `page_unit` (this page, then up to 6 pages back). A rating's `action` is NULL unless the page states one: never assume `reaffirmed`.

Any yaml under `pilot3/lexicon/` is read as a KPI lexicon by `kpi.load_lexicon`, so the note words sit in `pilot3/notes_lexicon.yaml`; a lexicon in that folder with another shape stops the `kpi` and `guidance` parts.

### O16. Document identity before extraction (T-093, 6 Nov 2026)

`reality_engine/pilot3/doc_identity.py` gives every `corporate_documents` row an identity verdict before a page is
extracted: company, fiscal year, type and date, one column and reason each, no model call. Verdicts are `ok`,
`set_aside` (a check failed), `unknown` (fewer than 200 characters in the first five pages: scanned/garbled, never
guessed), `on_drive` (the file is in the Drive archive index and was not downloaded) and `not_held` (neither on disk nor
in the archive index). `doc_identity` rows link to `doc` by `doc_key` = the sha256 (else `corp:<corporate_documents.id>`);
`registry.build_doc` drops a set-aside `doc_key` and `docs_collect.collect(..., set_aside=...)` skips that sha, so a
failure is flagged and left in the store, never deleted.

`resolve_file` tries the stored path through `config.resolve_stored_path`, then a sha-to-path index built once over the
raw store's sha-named folders (`docs_collect.SHA_DIRS`), then the Drive archive index kept by
`reality_engine/toolbelt/drive_fetch.py`. Only a `--fetch-drive` sample (at most 50 files) downloads from Drive; no bulk
download. The company check reuses `ar_wrong_company_scan.page_hits`/`alias_tokens`: a first-page miss re-reads the file
for its auditor's-report pages (a late name) and its own ISIN prefix or scrip code (a renamed company). The fiscal year
is the year in the text against the record date (annual reports and results); a 2022 report under a 2026 crawl date
fails. The type is the first-page text: a newspaper clipping, a meeting notice, AGM proceedings or a 1-2 page covering
letter is not an annual report or a transcript, and the text beats the BSE category in both directions (a transcript
under "Investor Presentation" stays a transcript; an annual report filed under "AGM" stays an annual report when its
pages carry the report). Date is `bse_dissem_ts`, then `publication_date`; when `doc_date` equals the crawl date and no
BSE/PIT field backs it the row is `crawl_date` and the real date, if any, is the page-1 letter's.

```bash
python -m reality_engine.pilot3.doc_identity_eval tasks/dsh_tasks/doc_identity_gold.jsonl   # 20 of 20 (was 5 of 20)
python -m pytest reality_engine/tests/test_pilot3_doc_identity.py -q                       # 21 passed
python -m reality_engine.scripts.doc_identity_scan --symbols KEC,INFY --processes 6        # report + CSV; default D:\RealityEngine\reports, use --report-dir .tmp/idreports in a workspace-write sandbox
python -m reality_engine.scripts.doc_identity_scan --sample 2000 --processes 6 --drive none # stratified projection sample
```

`--processes N` runs N shard processes that write CSVs the parent merges: this sandbox denies the named pipes
`multiprocessing.Pool` needs. Shards inherit stdout and read their ids from a JSON file; `--sample N --seed S` picks a
random sample stratified by `doc_type` (proportional allocation, weight `stratum_size/n`). The CSV adds `linked_url`
(the first http(s) link on page 1), `duplicate_of` (the lowest id of the same company+sha; the build then reads that
file once, while a hash under two symbols, equity and listed debt, is only counted) and `sample_weight`. Measured 6 Nov
2026:

- all documents of the ten pilot companies (831 rows), warm cache, 6 processes: 107 ok, 25 set_aside, 3 unknown, 78
  on_drive, 618 not_held (481 have no sha256 and 67 no path, so `no_hash`, not a failure), 4.5 s (5.4 s per 1,000).
- 2,000-row stratified sample, seed 20261106, **one process, cold: 32.3 s = 16.2 s per 1,000**; the whole table
  (127,253 rows) at that rate is **0.57 h**. The same 2,000 on **6 processes, cold (disjoint seed 20261107): 43.5 s =
  21.8 s per 1,000 = 0.77 h** — on this 8-core host the cold run is I/O-bound on the D: PDF store and 6 readers are
  slower than one; the warm-cache 6-process rate is 5.4–5.7 s per 1,000 (0.2 h projected), so parallelism only pays
  on a warm cache or a faster disk.
- the sample projects: ok 15,151, set_aside 1,083, unknown 64, on_drive 255 (indexed folders only), not_held
  110,699; 1,065 of 1,999 rows have no hash; of 934 hashed rows 256 are on disk, 4 in an indexed Drive folder, **10
  truly missing** (their folder was listed and has no file) and **664 in folders never listed** (`not_indexed`, not
  missing); the ten-company 39.1% was all "folder listed, file absent".
- cover letters: 13 rows (828 projected), all transcripts, 11 print a link — each is a call with no transcript held.
  The ten companies add 24 (20 transcripts, 4 annual reports), 16 with a link.
- duplicates in the table: 735 same-company sha groups, 790 repeated rows (ANNUAL_REPORT 551, CONCALL_TRANSCRIPT 182,
  INVESTOR_PRESENTATION 52, ANNUAL_REPORT_DEBT_ISSUER 5); 87 hashes sit under two symbols (equity + listed debt).
- Drive: the 9 ten-company folders that do not exist were checked against the other prefix; only
  `D_pdfs/MARUTI/ANNUAL_REPORT` has a file (1) under the alternate prefix, the other 8 exist under neither `pdfs/` nor
  `D_pdfs/`. The 2,000 sample's indexed on-drive files project to 255 files / 1.74 GB (6.8 MB each) / 0.21–0.47 h at
  2.91–6.66 s/file (both 8-transfer batch rates measured); the 42,318 projected `not_indexed` files are the unknown:
  if they are all in the archive, that is ~288 GB and 34–78 h of download, so a whole-table run must first list those
  folders (no download) and then fetch.

Known limits: the whole-file re-read on a first-page mismatch costs the large-file cases; a 1-3 page web-link letter
is set aside (nothing to extract) even though its label may be technically right; the Drive index covers only the
folders listed so far, so `on_drive` is a lower bound and `not_indexed` is not evidence of absence.

### O4. pilot3 precision, growth formulas and local OCR (T-049 E, merged unfinished 3 Nov)

- `reality_engine/pilot3/kpi.py`: generic labels (margin, revenue, ebitda) count only on table rows or sentences that also carry a period and a unit; segment comes from the table's row or column header; a chart value takes its period from the nearest axis label; every row has a confidence tier (table_row > table_chart > sentence > sentence_default) and readers prefer the highest. Lexicons in `reality_engine/pilot3/lexicon/` were tightened to match.
- `reality_engine/pilot3/queries.py`: growth, share and mix are formulas over stored rows, not extracted values: `kpi_value`, `kpi_growth` (YoY/QoQ via `prior_period`), `kpi_share`, `kpi_mix`, `book_to_bill`, `coverage_years`, `kpi_fy_sum`; `ratios.py` and `oracle.py` use them.
- `reality_engine/pilot3/ocr.py`: local RapidOCR (ONNX, CPU or DirectML; no model call, no network) for pages with no text layer, 300 DPI grayscale, into table `ocr_page` with word boxes in PDF points and mean confidence; resumable (`--max-seconds`). Pages come from three sources: `pages.db` `doc_page` rows with method `needs_ocr` (PDF from `doc.source_path`, doc_key kept exactly as `build.py` writes it to `doc_page`), sandbox `doc_text` `needs_ocr` pages of documents pages.db does not hold, and the empty-text pages of the `decks_full` PDFs `deck_figures` cites. A page already stored under a key naming the same document (a sandbox `doc_alias` key, or the `decks_full/<sha>` key) is skipped, so no page is read twice. `--pages-db` (default `D:\RealityEngine\pilot3\pages.db`) chooses that source; `''` disables it. The sandbox sources are skipped when the loop database is not on the machine, so a profile build OCRs from pages.db alone (T-121); `build --part ocr` runs this into `<stem>_ocr.db` inside `all`, before `pages`, and `pages`/`extract` read it automatically. `reality_engine/pilot3/hp_ocr.py` (T-052) re-reads the same page set on the HP with Microsoft TextRecognizer at 300 DPI grayscale: `plan` resolves each page's PDF exactly as `pending()` does (old `history/…` keys mapped through `doc_alias`) and copies only those PDFs, `run` starts the resumable `hp_ocr_pages.py` driver as a hidden session-0 task and waits, `fetch` writes `ocr_textrec.db` with the same `ocr_page` columns plus `low_conf_numbers` and `error` (`method='ocr_textrec'`, word boxes in PDF points), `compare` writes `OCR_COMPARE.html`, `cleanup` removes the package, certificate, tasks and copied PDFs from the HP. A page that will not render at 300 DPI or still fails after two retries keeps an error row. `kpi.py` reads `ocr_page` and marks rows with the row's own method and `ocr_conf`; `registry.py` and `kpi.py` prefer `ocr_textrec` over `ocr_rapid` when several `--ocr-db` hold the same page.
  ```bash
  python -m reality_engine.pilot3.ocr --out D:\RealityEngine\pilot3\ocr\ocr_KEC.db --symbols KEC --max-seconds 36000
  ```
  The run is resumable per `ocr_page` key, so a later run picks up the pages this source adds. The OCR databases are merged into the core db by the `pages` and `extract` parts of `build.py --ocr-db` (O5).
  ```bash
  python -m reality_engine.pilot3.hp_ocr plan
  python -m reality_engine.pilot3.hp_ocr run --fresh
  python -m reality_engine.pilot3.hp_ocr fetch
  python -m reality_engine.pilot3.hp_ocr compare
  python -m reality_engine.pilot3.hp_ocr cleanup
  # T-188: a folder of single-page PDFs instead of ocr_page rows; word boxes instead of a database
  python -m reality_engine.pilot3.hp_ocr plan --pdf-dir <dir> --plan-out <plan.jsonl> --stage <stage>
  python -m reality_engine.pilot3.hp_ocr fetch --words-out <dir>
  ```
  `plan --pdf-dir` writes one page per `<stem>.pdf` (`page_id` = the stem, `symbol` = `frozen2`, page 1), so `run` and `cleanup` are unchanged; `fetch --words-out` writes `<page_id>.json` (`[x0, y0, x1, y1, text, conf]` in PDF points) and `ocr_log.csv` (`page_id, seconds, words, errors`) instead of `ocr_textrec.db`. `reference_pages transcribe --ocr-words <dir>` then builds the reader layout from those words (`docs/V2_SCHEMA_CONTRACT.md` section 12, T-188). The MSIX has to be installed from the interactive session (see `machines/HP_LAPTOP.md`: `Add-AppxPackage` over SSH fails `0x80070005`).
- **T-052, 3 Nov 2026.** The MSI RapidOCR runs finished 1,452 pages (`ocr_{KEC,BAJFINANCE,HINDALCO}.db`: KEC 110, BAJFINANCE 354, HINDALCO 988) and left one `pages.db` page pending after an "Overly large image" failure. The HP TextRecognizer re-read those 1,453 pages from 242 PDFs (1,013.5 MB) in 754 s (12.6 min) on 3 Nov: 1,429 pages with text and word boxes and 24 error rows (BAJFINANCE 18, HINDALCO 6: 23 `NullReferenceException`, and one HINDALCO page 11520x8064 pt that cannot render at 300 DPI and failed on the MSI too), 486 pages with a number under 0.9 confidence. `ocr_textrec.db` holds a row for every planned page; `OCR_COMPARE.html` has the two-engine table and ten sample disagreements. The 24 error pages (18 BAJFINANCE annual-report pages and 6 HINDALCO pages) have no text. The package, certificate, both tasks and the copied PDFs were removed from the HP after the fetch; the worker did not write `reality_engine/data`.
- **Test:** `reality_engine/tests/test_pilot3_ocr.py` (fixture pages.db, sandbox and OCR dbs and a tiny PDF; `ocr_page` monkeypatched, no real OCR: pages.db keys, alias/decks dedupe, `--pages-db ''`, `doc_page`/FTS fill, `kpi --ocr-db` merge, and the method choice — `ocr_textrec` wins over `ocr_rapid` in either db order, in the registry and in the kpi merge; T-188 adds the pdf-dir plan and the `--words-out` files with a failed page kept). The file shadows pytest's `tmp_path` with a `.tmp` directory, as `test_pilot3_second_read.py` does: the dsh sandbox denies a file inside the 0700 directory `tempfile.mkdtemp` makes.
- `reality_engine/pilot3/kpi_oracle.py`: the KPI and transcript oracle report (was a `.tmp` script): `python -m reality_engine.pilot3.kpi_oracle --kpi <db> --tr <db> [--detail]`.
- Next: the controller rebuilds `pilot3.db` with the four OCR databases and reruns both oracles; the HP page OCR itself is complete (above).

### O5. pilot3 in one database, served by the reality-data MCP (T-049 F, merged 3 Nov)

- `reality_engine/pilot3/build.py` and `registry.py` load documents and pages from `D:\RealityEngine\pilot3\pages.db` (sandbox pages only where pages.db lacks a document; `doc_alias` maps old sandbox keys) and run the extractors into the same file; the real database is `reality_engine\data\pilot3\pilot3.db` (gitignored, 142 MB on 3 Nov). `schema.py` and `__init__.py` carry the new tables and path. `--ocr-db` may be given once per company OCR database (T-052): the `pages` part writes an `ocr_page` text into its `doc_page` row (the method from the `ocr_page` row, `ocr_textrec` preferred over `ocr_rapid`; `ocr_conf` kept, `doc_alias` used for a sandbox key) before the FTS index is built, so `doc_page_fts` and `pilot3_search` find the OCR text; the `extract` part passes the same databases to `kpi.py --ocr-db`.
  ```bash
  python -m reality_engine.pilot3.build --out reality_engine\data\pilot3\pilot3.db --part all --ocr-db D:\RealityEngine\pilot3\ocr\ocr_KEC.db --ocr-db D:\RealityEngine\pilot3\ocr\ocr_BAJFINANCE.db --ocr-db D:\RealityEngine\pilot3\ocr\ocr_HINDALCO.db --ocr-db D:\RealityEngine\pilot3\ocr\ocr_textrec.db
  ```
- `plugins/reality-data/server/lookups_pilot3.py` (read-only via `connect_ro`, small replies, every row with provenance: table, source document + page or store row, `known_at`; `as_of` drops later and undated rows) backs thirteen tools registered in `plugins/reality-data/server/server.py`: `pilot3_fact` (T-186, 11 Nov 2026: one answer-ready number for a company/metric/period/basis -- it routes to the preferred financial line, ratio, company-stated KPI, holding category or share count and returns value, unit and scale word, period, basis, source document + page, `known_at` and, for a derived figure, the formula with its input rows, plus alternatives and `why_this_one`; blueprint section 9o. T-198, 12 Nov 2026: when the answer is a derived figure and the company's own `kpi_series` row exists for the same metric/period/basis -- any check status, quarantine included -- the reply also carries `company_stated` {value, unit, scale_word, period, basis, definition, source, known_at, `check_status`, `why_not_preferred`} and `why_this_one` names it, so a derived figure is never called "the preferred" one alone; blueprint section 9g, build guide section 13), `pilot3_kpi`, `pilot3_fin`, `pilot3_ratio`, `pilot3_holding`, `pilot3_statements`, `pilot3_topic` (T-194: a theme across every call and document in one call, grouped by document date, with the statement quotes verbatim, the related guidance / KPI / page-cell / `event` rows and the count of what the limit cut), `pilot3_docs`, `pilot3_search` (FTS over doc_page; since T-194 the exact phrase first, money normalised, the short printing ranked after it, the reply stating "N page(s) match ... k shown" with `pages_matched` / `pages_short` / `pages_like` and the hits grouped by document), `pilot3_guidance` (the forward targets of O6), `pilot3_obs` (T-239: hy4 observations), `pilot3_events` (T-239: T-231 events) and `pilot3_sql` (bounded). The server's instructions route every company in the routed store's `company` table to them first (T-090: the text and the code name no company list; T-203: the store is the registered one that holds the symbol), and a guidance/outlook/target/corridor question to `pilot3_guidance` before the other text tools. **`pilot3_kpi`** orders by the extractor's `conf_rank` descending, then a deck/results/press-release/annual-report row before a transcript row, then dimension total and `known_at`: the first row is now the best source (3 Nov 2026). Its SQL window is 30x the reply size (4 Nov 2026): at 3x, a measure restated in many filings filled the window with its higher-confidence duplicates and the lower-confidence period series never reached the reply (Bajaj's quarterly GNPA, KEC's order intake trend returned only old annual rows). The words an investor uses now resolve to the stored metric names (`_KPI_WORDS`, T-165, 10 Nov 2026: NIM / net interest margin -> `nim_pct`, credit cost / losses and provisions to assets -> `credit_cost_bps`, cost of funds / cost of borrowings -> `cost_of_funds_pct`), and an empty reply separates 'not held' from 'held but quarantined': `held_quarantined` names the periods whose only rows the row check hid and says `include_quarantined=true` shows them (CHOLAFIN Q2FY27 NIM 7.9 is exactly that; the metric name is no longer hidden from the alias search by a quarantine). **`pilot3_holding`** returns every filed category row of the quarter by default (promoter, public, `mutual_funds`, `fpi_total`, insurance, `central_government_or_president_of_india` ...) with `pct` and the `pct_basis` its percentage is printed on, one row per category and quarter, the XBRL parse before the `shp_index` copy, and takes `category` (government / GoI / DIPAM, FPI / FII, MF / mutual fund, promoter, public, retail, DII; a no-match filter returns no row and lists `categories_held`) and `quarters=N` for a multi-quarter path (an SHP filed at a record date inside a quarter is not a trend point; one newer than the last quarter end is kept as the newest filing). The quarter in force is the latest one with an XBRL filing, so a newest quarter holding only its `shp_index` promoter row cannot hide the complete previous quarter (Vodafone Idea's GoI 49%, T-165). It also returns the named holders (top 12 by shares; `all_holders=true` lists every named holder including the `pac_*` disclosures with `pac_name`), the filing's own `promoter_pledge` answer (the three flags, promoter and pledged shares, the printed pledged percentage and an `answer` sentence), the `pct_basis` the printed percentages are on and `quarters_held`/`categories_held` (T-088, 6 Nov 2026). **`pilot3_search`** takes `period` (Q1FY27 / FY26), `date_from`+`date_to` (filing window) and `doc_type`; it fetches the OR and AND FTS candidates (bm25), normalises bm25 inside the OR set (best = 1.0, the rest keep their ratio) and adds +0.20 for a page carrying every query word, +0.35 for a filing inside the window, +0.35 for a page that prints the period and +0.20 for the document type named. The `period` argument is normalised through `norm_period`, so the reply echoes a canonical label (FY27, Q3FY26) and a label can never be prefixed twice; a matching page under a document with no filing date no longer raises `IndexError` in the ranker (it reads the page's `known_at` as well). **`pilot3_statements`** takes `period`, `rank_terms` (the question's own words) and `latest`; `topic` now ranks the tagged statements first instead of filtering (the sentence that answers "what did they say about margins" is often tagged `nim` or `other`), `topic_matched` says whether any returned statement carried the tag, and the order is topic, period, how many of `rank_terms` the statement carries, then newest call and sequence. When no stored statement carries the topic, it searches the calls' own `doc_page` text (bm25, newest call first, the date window and `latest` respected) and returns those rows with `fallback: "doc_page_bm25"` and provenance table `doc_page` (4 Nov 2026). Tests: `plugins/reality-data/tests/test_lookups_pilot3.py` (32 tests: 31 pass, 1 skipped (MCP stdio), 10 Nov after T-165).
- **T-242 retrieval fix 1 (25 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `server.py`, `synonyms.json`).** `pilot3_fact` and `pilot3_kpi` query `obs_fact` (`record_type='number'`) alongside `kpi_series`, ranking verified `obs_fact` rows ahead of unverified `kpi_series` or `page_cell` rows while keeping filed XBRL/`fin` rows first, falling back to `obs_fact` before `found=false`, and labelling `status` and `source='obs_fact'`. `_norm_measure`, `_same_series`, and `_pick` split on `[_.]+`, strip `NEW:`, match spaced/hyphenated `obs_fact.period` forms (`H1 FY27` == `H1FY27`), and add fallback aliases `pbt -> profit_before_tax`, `gwp -> gross_written_premium`, `capacity utilisation -> capacity.utilisation` (with `synonyms.json` extended). `_nearest` returns `value`, `unit`, `period`, `printed_label`, and `status` for `obs_fact` number rows. `pilot3_statements` applies `latest`, `period`, `rank_terms`, and `status` to `obs_fact` statements, merges them with `transcript_statement` before `row_cut(15)` with verified `obs_fact` first, and drops duplicate `transcript_statement` sentences. `pilot3_guidance` passes `period` to `obs_fact` and ranks verified rows first; `server.py` `INSTRUCTIONS` name `pilot3_obs` and the verified `obs_fact` wiring. Tests: `plugins/reality-data/tests/test_lookups_pilot3.py` and `reality_engine/tests/test_obs_wiring.py`.
- **T-242 retrieval fix 2 (25 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `plugins/reality-data/tests/test_retrieval_fix2.py`).** Audit 2's remaining causes, fixed in the read-only lookups. (1) `_obs_statement_rows` ranks the call a question or `date_from`/`date_to` names first: `_text_day` reads the day out of the topic/terms/rank_terms text ("2026-05-27", "27 May 2026"), the window filters on the document's filing date (`COALESCE(d.filing_date, known_at)`, not the filing record alone), and the row score gains `day_rank` (distance to the named day) after status, so "In the 2026-05-27 call" no longer leads with the newest call; `pilot3_statements` fills a served `obs_fact` row's speaker from the matching `transcript_statement` row (and a kept transcript row's from `obs_fact`) where one is empty. (2) `norm_period` and `_obs_period_clause` read printed dates: "September 30, 2026", "30th Jun'25", "30-Jun-25", "Mar-26", "as of 31 March 2026" and "Q4’FY26" map to their fiscal quarter and to the stored period through a key of letters and digits only (spaces, hyphens, commas, apostrophes and ordinals removed), so `fact('liquid cash', period='September 30, 2026')` finds the verified 1,190 INR mn row. (3) `_obs_rows` elects the row whose `printed_label` is the words asked over a fuzzy `NEW:` measure match, adding a label-exact measure to the candidates (a derived measure only when the label itself names a movement, "PAT up"); `_pick`'s derived-token filter still keeps `revenue_growth_yoy` out of a level question. (4) `pilot3_guidance` serves ONE current row per metric+period: `_guidance_elect` prefers the full-year target over the balance-of-year restatement ("INR80 crores for the year" over "the balance INR75 crores for the next three quarters") and serves the dropped row under `alternatives` with `why_not_preferred`. (5) `_fact_route` routes a filed `shp_category` only for holding/shareholding/stake/shareholders wording or a bare holder word (`promoter`, `FPI`, `DII`, `MF`), so "retail deposits" no longer lands on the `retail` category. Tests: `plugins/reality-data/tests/test_retrieval_fix2.py` (5) plus `test_lookups_pilot3.py` (103, 1 skipped). Re-run of audit 2's 48 questions in-process on its 8 stores (as_of 2026-11-25, plain arguments): numbers 24R/1P/1W/0M (was 20/1/3/2), guidance 6R (was 5R/1P), statements unchanged under the same no-date call (8R/6P/2M; the named-call fix acts when the caller passes the date or the question's words, which audit 2 did not); overall 38R/7P/3W/2M of 48 (was 33/8/3/4). Audit report `C:/RealityEngine/t242/retrieval_audit2/report.md`; no store schema or loader change.
- **T-242 retrieval fix 3 (25 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `server.py`, `reality_engine/answer/seeded_run.py`, `plugins/reality-data/tests/test_retrieval_fix3.py`).** Audit 3's remaining causes. (1) Within ONE named call (`date_from == date_to`) `_obs_statement_rows` scores the ask's words from `rank_terms`, `topic` AND `terms` (word overlap with the statement and `question_context`, plus a measure-code overlap), after the day rank, so the best-matching remark of that call comes first instead of the newest one; with no named call the old order stands. (2) `pilot3_statements` serves 25 statements for a single named call and 10 otherwise: `limit` defaults to `None` so the named-call window is not capped by the old 10 default, and `coverage.cut` still reports the cut. (3) `_label_covers` lets a printed label whose tokens are a subset of a `NEW:` measure code match when every extra code token is a movement word ("Water withdrawal" -> `NEW:water_withdrawal_reduction_yoy`, "Dependence on third-party water" -> `NEW:third_party_water_dependence_reduction_yoy`), used by `_pick`/`_obs_rows`; a label with a non-movement extra token still does not reach a derived measure. (4) The `pilot3_statements` tool description in `server.py` (the MCP-visible text -- the audit read the lookups docstring, which is not the registered description) and the lookups docstring tell the caller to pass the named call's date as `date_from` and `date_to`; `seeded_run.RULES` mirrors it. Tests: `test_retrieval_fix3.py` (12-remark call: the asked remark first; the 25-statement named-call window vs 10; both ADFFOODS-style labels). Audit-3 replay on the same 8 stores (pinned per company, ask-word grading): numbers 27/27 R (audit 3: 25 R + 2 not found), guidance 5/5, statements 10 first + 1 second of the 11 truth rows the ask words locate (audit 3 on those 11: 1 first / 8 later / 2 absent); 5 asks' truth rows are outside the held quote text and were not graded.
- **T-242 retrieval fix 4 (25 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `server.py`, `plugins/reality-data/tests/test_retrieval_fix4.py`).** Audit 4's remaining causes. (1) A named call (`date_from == date_to`) now filters BOTH statement sources to its own documents. The `transcript_statement` query in `pilot3_statements` gains `AND (t.call_date BETWEEN <day±3> OR d.filing_date BETWEEN <day±3>)` -- built before the date filters, it previously had none, so those rows came newest-first from any call -- and `_obs_statement_rows` reads each document's printed call date once (`MAX(transcript_statement.call_date)` per resolved `doc_key`, `call_days`) and drops a statement whose call date AND filing date (else `known_at`) are not within 3 days of the named day; `coverage.outside_date_filter` counts the dropped calls (fix 5 supersedes the SQL window: the `obs_fact` source now filters by the matched document set). (2) The named-call window arrives whole: one statement per answer turn (`one_per_turn`, no whole-turn expansion; fix 9 later allows up to three sentences of one turn), quotes trimmed to 240 characters around the ask's own words before any row is dropped (`_trim_around`), and a row's repeated title, empty fields, one-document `doc_key` and the full document path in `provenance.source` (now `p<page>`) removed, so the 25-row window fits the unchanged 19 kB reply cap (`REPLY_BYTES`, the hard cap is 20 kB). Sweep of 100 named-call replies on the eight audit-4 stores (up to 3 calls each x margin/growth/capex/debt/demand): 99 delivered every matched row with no `rows_cut`; the one trimmed reply (BIKAJI 2026-08-06 "debt", rows spanning 3 documents) served 25 -> 15. (3) `_fact_route` sends a share-capital label asked WITH a period to the printed line (`equity_share_capital`/`kpi_series` for that period, via `_obs_covers`/`_kpi_covers`) instead of the latest share count; `fact()` falls back to the `share_capital` route only when no held table prints the label for the period, and a bare "Share Capital" still answers the share count. Replays in process with each store pinned (`REALITY_PILOT3_DB`, `connect_ro`): BIGBLOC `statements(topic='sustainability initiatives', 2026-08-10)` 15 rows all from the 2026-11-04 call -> 25 rows, every row of the 2026-08-10 call (filed 2026-08-13); a named 25-row window delivered 15 rows (`rows_cut` 15, ~16.9 kB) -> 25 rows, no cut (~17.7 kB); APEX `fact('Share Capital', period='Mar-25')` returned 31,250,000 shares of 2026-09-30 (the 313.0 Rs Mn line only as an alternative) -> 313.0 Rs Mn Mar-25. Tests: `test_retrieval_fix4.py` (3 pytest functions: other calls' rows dropped from both sources for both the printed call date and the filing date; 25 rows under 19 kB with the matched words kept and no `rows_cut`; the printed line with a period vs the share count without one).
- **T-242 retrieval fix 6 (26 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `server.py`, `plugins/reality-data/tests/test_retrieval_fix6.py`).** Audit 6's misses, its one wrong value and its statement ranks, fixed in the read-only lookups. (1) **Held guidance is reported.** `pilot3_guidance` resolves the metric NAMES without the quarantine filter, and when no served row matches it returns `held_quarantined` -- one line per quarantined target with metric, period, low/high, unit, `said_on` and page plus `include_quarantined=true` (the fact path's `_fact_held_quarantined` pattern), never as the answer; a target held only in `obs_fact` (`record_type='guidance'`, e.g. ICICIGI motor loss ratio 65-67% p15) is served with `source='obs_fact'`, including a row filed under a longer measure ("revenue growth" -> `revenue_growth_yoy`, ARVINDFASN FY27 12-15%) and a row whose target period the call did not print (the period asked, `period_source='unstated'`). (2) **One alias map and printed periods.** `_MEASURE_ALIASES` gains `profit_after_tax -> pat`, `net_profit -> pat` and `installed_capacity -> capacity.total`, used by every route `_pick` feeds (fact, fin, kpi, ratio, guidance, obs); `_obs_period_clause` adds the label as printed ("As on 30th Sept, 2026" answers itself) and, for a natural date, matches the full day keys as a prefix/suffix, so a label like "Quarter ended September 30, 2026" is found; `_period_matches` applies the same reading to `page_atom` / `pilot3_cells` / `kpi_series`. (3) **Filed-first on a >20% contradiction.** `_fact_filed_conflict` compares a served transcript observation with a filed results / press-release row of the same measure and period (`_money_base` reads "Rs. Crore"/"Rs. in Crs." spellings), serves the filed value first and lists the call remark as an alternative with `conflict: true`, explained in `why_this_one` (Owner 24 Nov: a call is unverified until a filing matches it within 1%). (4) **Same-call sentence ranking and both dates.** Inside a named call `_sentence_hits` scores ONE sentence (not the answer turn): every ask word present first, then ask words close together (two within four tokens), then occurrences; `_group_ask_rank` applies the same key to the merged tagged/obs/page list after fix 3-5's order, so `statements("industry growth")` leads with "the growth of industry ... 26.9% ... 16.0%". `_trim_around` keeps the window covering the most ask words and never cuts the asked word in half; a named call's quote cuts go 240 -> 170 -> 20 rows; `_named_call_dates` adds `filed` and `call_date_printed` to each row where they differ from its `call_date`, and a row names its `doc_key` only when its document is not the call's main transcript, so the 25-row window stays under 19 kB (widest replay reply 18,664 B). Replay of all 48 audit-6 rows on the same eight pinned stores (`REALITY_PILOT3_DB`, mode=ro, in-process; job-local `.tmp/replay_t242.py`): **36 R / 5 P / 1 W / 5 M / 1 N -> 45 R / 2 P / 0 W / 0 M / 1 N**, 0 of the 36 R rows lost; gained R are ARDEE installed capacity 156,950 MTPA with the printed period, CHOLAFIN "profit after tax" 1,630.34 cr, 5PAISA Q4FY26 PAT 10.8552 cr (was the transcript's FY26 total 44.3), the ACEVECTOR/ARVINDFASN/ICICIGI/BANSWRAS asked sentences at rank 1, and ARVINDFASN FY27 12-15% / ICICIGI 65-67% guidance served. The two P are CHOLAFIN `opex_to_nti` FY27 (quarantined, disclosed, not served) and BANSWRAS "order book" (a same-call sentence prints the phrase at rank 1; the audit's own "completely full" sentence sits at rank 5). Tests: `python -m pytest -q plugins/reality-data/tests/test_retrieval_fix6.py` (7 tests: quarantined guidance reported and shown on request, obs-only guidance served, `profit after tax` routed to `pat`, the printed as-on period, the filed-first conflict, the all-ask-word sentence first, both dates on a named-call row); fix 2-5 and the lookups suite pass beside it (124 passed, 1 skipped).
  - T-242 fix 6 regression (`plugins/reality-data/server/lookups_pilot3.py`): on a `pilot3_guidance` miss, a miss lists available metrics (those with served rows) and `held_quarantined`.
- **T-242 retrieval fix 7 (26 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `plugins/reality-data/tests/test_retrieval_fix7.py`).** Audit 7's three causes, fixed in the read-only lookups; no store schema change and no rebuild. (1) **The company's own figure first.** `_scope_rank`/`_scope_label` read `obs_fact.entity_scope` (company / '' / NULL -> 0, subsidiary -> 1, industry / country / peer / customer -> 2) and `_ask_row_rank` sorts `fact`, `kpi`, `fin`-from-`obs_fact` and guidance rows by (verified, scope, unit family, period kind, no component scope); another scope's row is served only under `alternatives` with `scope: "industry figure"` (etc.), and a period holding ONLY another scope's figure answers `found: false` with that figure labelled there -- never as the answer. `_obs_rows`, `_obs_fin_rows`, `_obs_kpi_rows` and `_obs_statement_rows` carry `entity_scope` on every row. (2) **C1: the paraphrased ask inside a named call.** `_sentence_hits` scores SENTENCES (not answer turns) and now also counts the ask's measure words (`_measure_words`: `_ASK_SYNONYMS` capex -> invest/spend/capital expenditure, demand -> volume/offtake, margin -> EBITDA/profitability, plus the committed `synonyms.json` groups) and a figure + period when the ask is quantitative; `_ask_weights` weighs an ask word this reply prints once at 1.5 ("Bokaro", "press"), `_ask_tokens` drops the grammar words, `_group_ask_rank` sorts by (every ask word in one sentence, then the weighted score) with the fix-6 proximity as the tie-break, and a year ask rates a quarter sentence lower. Quotes/period ranks: "How much will they invest this year and where?" on ARE&M 2026-08-11 goes from rank 24 to rank 1; AMBER 2026-11-19 order 11 -> 1, AEQUS 10-26 2 -> 1, ANANDARTHI 10-16 customer 12 -> 3. A tie at the 25-row window's edge widens the page (`_TIE_WIDEN` 15, bounded by `REPLY_BYTES` 0.9) instead of cutting a matched row; its byte guard keeps the fix-4 25-row window exactly 25. A topic-only named call (no `rank_terms`) keeps the fix-6 order. (3) **C2: the group's full-year guidance.** `_guidance_demote_components` holds back a row whose quote names a WOS/subsidiary board approval / brand / division BEFORE `current_rows` collapses it (ARE&M's ARACT 2,320-crore approval no longer replaces the call's 1,700-crore group estimate) and `_guidance_elect` re-elects the group target over a balance-of-year row; the dropped row is listed with `why_not_preferred` naming the component. A guidance observation filed under a placeholder measure (`NEW:<revenue_or_ebitda_growth_expectation>`) is reached by the ask's own measure words in the code (BAROEXT "revenue growth" FY27 35-40% now served). (4) **C3: period, unit family and scope on a number.** `_unit_family` reads `%`, "₹ in Crs." and "crore"/"cr" spellings and `_money_inr_cr` converts them, so AUM (money) is no longer answered with its growth % (ANANDRATHI 108,377 crore, not 18.4%); `_component_scope` reads the `segment`/`product`/`plant` columns AND the deck's `series_title`/`group_path` ("Q2FY27 Highlights from Sale of Ethanol" carries ASALCBR's 2% slide), so the company's 7% margin is served; `_period_kind_rank`/`_asked_period_kind` demote a half/as-on row when a quarter is asked. Replay (in process, the 8 audit-7 stores pinned `REALITY_PILOT3_DB`, `mode=ro`): **29 R -> 38 R** at commit `518e7df2` (the fix-7 report records 37; 9 non-R rows now answer first: ASALCBR margin, ANANDRATHI AUM, AMBER order, AEQUS order 10-26 and 08-04, ANNU guidance, ARE&M capex statement, BAROEXT guidance, ARE&M guidance; 1 row lost: BMW operations to rank 2 of 26, restored by fix 7b), audit 6 keeps all 36 R rows (+ ICICIGI industry growth P -> R; 38 R on the replay's 44 graded rows). Tests: `python -m pytest -q plugins/reality-data/tests/test_retrieval_fix7.py` (8 tests: company vs industry figure, an industry-only figure as a labelled alternative, AUM money vs growth %, the component margin, the paraphrased capex sentence, the WOS-approval guidance election, the placeholder-measure guidance, the stem-match score); the fix 2-6 suites and `test_lookups_pilot3.py` pass beside it (132 passed, 1 skipped). The replay harness is the job-local `.tmp/replay.py` (96 rows, both audits, full stored text for a scored row).
- **T-242 retrieval fix 7b (26 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `plugins/reality-data/tests/test_retrieval_fix7.py`).** Audit 7's one lost R row. The rare-word weight (`_ask_weights` 1.5 when the reply prints an ask word once) was earned by a sentence that only carried an inflection: BMW "Has the new facility begun running at full capacity?" ranked "…before we run at full gallop…" (operations/run/full, score 4.0) above "…the facility has yet to commence full operations." (operations/facility/full, 3.5). `_sentence_hits` now pays the rarity bonus only when the sentence prints the asked word itself (`word in tokens`); a stem-only match ("running" -> "run") scores at most 1.0, tying the two at 3.5 and handing the tie to the fix-6 proximity (7 ask-word occurrences vs 5), so the facility sentence is rank 1. Replay of both audits (96 rows, the same harness): audit 7 **38 -> 39 R** (#26 rank 2 -> 1, the only changed row), audit 6 **38 R unchanged**, 0 R lost either side; the audit-6 list grades 44 rows (4 of its statements carry no quote in its report), so the brief's "audit 6 >= 45 R" is unreachable by this harness -- 38 R is the measured baseline and it is unchanged. Tests: one added (8 in `test_retrieval_fix7.py`; 132 passed, 1 skipped with the fix 2-7 suites and `test_lookups_pilot3.py`).
- **T-242 retrieval fix 7c (26 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `plugins/reality-data/tests/test_retrieval_fix7.py`).** Audit 6 row 6 (`fact("adjusted EBITDA","H1 FY27")`, ACEVECTOR) is NOT a fix-7 regression: its grade is wrong. The store's own `entity_scope`/`segment` say the 16.7 crore figure is **Unicommerce's** -- deck p11 (FAQ Q10): "Revenue grew 15% YoY to ₹110.4 crore in H1 FY27 from ₹96.3 crore in H1 FY26, while Adjusted EBITDA was ₹16.7 crore in H1 FY27, compared with ₹19.7 crore in H1 FY26", the same series as the SaaS segment's 16.7 / 19.7 / 8.8 chart on p8 -- while ACEVECTOR's consolidated adjusted EBITDA is **(26.9) crore**, deck p4 ("CONSOLIDATED (H1 FY27)" "Revenue & Adjusted EBITDA (₹ Cr)"), the figure the call repeats ("Adjusted EBITDA loss has slightly increased", H1 FY26 (9.3)). Two fix-7 keys demote the p11 row independently -- `_scope_rank` (subsidiary -> 1) and `_component_scope` (its `segment` column) -- and a replay with the subsidiary rank neutralised (`_scope_rank` subsidiary -> 0, monkeypatched, nothing else touched) changes no row at all: the component key alone still keeps p4 first. The audit-6 R therefore cannot be recovered without serving a subsidiary's figure as the company's answer; row 6 should be re-graded to -26.9 crore (consolidated, deck p4), and the audit's "deck p11 'Adjusted EBITDA ₹16.7 crore in H1 FY27'" quote is Unicommerce's sentence. The defect the mis-grade exposed is real and is fixed: `_scope_label` returned None for `entity_scope='subsidiary'`, so the reply offered 16.7 crore as an UNLABELLED alternative; it now says whose figure it is, naming the row's own `segment`/`product`, so ACEVECTOR's alternative reads `"scope": "subsidiary figure (Unicommerce)"` (a row with no name says `"subsidiary figure"`). Replay of both audits (96 rows, the same harness, `PYTHONIOENCODING=utf-8`): audit 7 **39 R unchanged**, audit 6 **38 R + row 6 P unchanged**, no other row moved. Tests: one added (9 in `test_retrieval_fix7.py`; 133 passed, 1 skipped with the fix 2-7 suites and `test_lookups_pilot3.py`).
- **T-242 retrieval fix 5 (26 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `server.py`, `plugins/reality-data/tests/test_retrieval_fix5.py`).** Retrieval audit 5's cause 1: a call named by the date it PRINTS lost its `obs_fact` statements and its `doc_page` hits whenever the filing came more than 3 days later (11 of 16 sampled calls), because both sources were fetched through a filing-date window and `_obs_statement_rows`' Python near-day check could only drop rows, never rescue them. `_named_call_docs(sym, day)` now selects the documents of the named call first -- a document matches when the call date its transcript prints (`MAX(transcript_statement.call_date)` per resolved `doc_key`) OR its filing date is within 3 days of the day named -- and `pilot3_statements` passes that set to `_obs_statement_rows` (`call_docs`, filtered as `COALESCE(d.doc_key,o.doc_key) IN (...)`; the old date window is kept only for a row whose document the store cannot resolve) and to `_call_page_hits` (`doc_keys`, an `IN` on `d.doc_key`), so the remark is served under the printed call date and under the filing date alike. The transcript source keeps fix 4's filter, the ask-word ranking (fix 3) and the 25-row window under 19 kB. Replay (in process, every store pinned `REALITY_PILOT3_DB` and opened `mode=ro`, `as_of=2026-11-26`): AEGISVOPAK call 2026-11-03 (filed 2026-11-10) went from 25 rows / 0 `obs` rows / asked quote absent when named by the call date to 13 `obs` rows with the asked quote at rank 1, identical when named by the filing date; the 16 audit-5 statement questions asked by their printed call date went from 4 R / 3 P / 9 M to **15 R / 1 P / 0 M**, max reply 18,801 bytes (cap 19,000) and no `rows_cut`. Tests: `python -m pytest -q plugins/reality-data/tests/test_retrieval_fix5.py` (3 tests: one call printed 3 Nov and filed 10 Nov, its `obs` statement and its page hit served by either date, no other-call row); the fix 2-4 suites pass beside it.
- **T-242 retrieval fixes 8 and 8b (26 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `server.py`, `plugins/reality-data/tests/test_retrieval_fix8.py`, `test_lookups_pilot3.py`).** Audit 8's three causes, fixed in the read-only lookups; no schema change and no rebuild. (1) **The prepared-remarks sentence.** A named call still serves one row per answer turn (fix 9 later allows up to three sentences of one turn), but the turn's rows are now all kept and a PREPARED turn serves its best-scoring sentence instead of its first (ADSL p4 prepared remarks open on revenue growth and print "large contracts are taking longer to conclude" 12 rows later), and a prepared turn is admitted past the 25-turn Q&A window -- the Q&A turns keep their first row and the page-text window its old size, so no new rival row is added. `_ask_weights` becomes an IDF bucket over the reply's structured rows (page-text snippets excluded from the frequency count): 2.5 when the reply prints the ask word once, 1.5 when at most a fifth of the rows do, else 1.0, so one rare ask word outranks several common ones; the `_ASK_SYNONYMS` paraphrase table gains deal/deals -> contract/order, convert/close -> conclude/concluded, consolidation -> integration, strength(s) -> strong/team, changed -> transitioned, poor -> disappointment, customer -> clientele. (2) **A quarantined KPI is never served (fix 8b).** Owner's 8 Nov ruling stands: every extracted row is verified / unverified (served labelled) / quarantined (NEVER served). Fix 8 briefly served the only matching quarantined `kpi_series` row with `check_status: "quarantined"` and a `warning`; fix 8b removes that path, so `pilot3_kpi` hides the row and, when no clean row matches, returns `found=false` with `held_quarantined` (period/dimension, row count, the `include_quarantined=true` hint) -- the pre-fix-8 contract again (`test_lookups_pilot3.py`'s KEC GNPA case asserts held-and-not-served). The 144-row audit-6/7/8 replay against live main keeps 0 R lost; audit 8 is 27R -> 32R, the quarantined BLUESTARCO capex 130 crore and AFFORDABLE order intake 22 crore back to M with `held_quarantined`. (3) **A disclaimed target is never first.** `_GUIDANCE_DISCLAIMED` ("no guidance", "not guiding", "aspir*", "hope to", "wait and see", "too early to") demotes a guidance row to `alternatives` with `why_not_preferred` naming it, and the final sort keeps a disclaimed row last whatever its check status; a money ask ("capex") drops `NEW:*share` / `*_allocation*` / `*_pct` measure rows (`_guidance_noise_measure`), and `_MEASURE_ALIASES` gains `capital_expenditure -> capex` (ALKEM's AR p330 1,036 crore was held in `kpi_series` and unreachable through fact/fin). Replay of audits 6, 7 and 8 (144 rows, job-local `.tmp/replay_f8.py`, same harness on each checkout, stores pinned `REALITY_PILOT3_DB`, mode=ro, `PYTHONIOENCODING=utf-8`): **live main (a2b7bce9) -> branch = audit 6 40R -> 40R, audit 7 35R -> 35R, audit 8 27R -> 34R (+7: ADSL deals, ALKEM capex 1,036 cr, BLUESTARCO capex 130 cr and EBITDA margin 6.5%, AFFORDABLE order intake 22 cr, ALKEM Occlutech, ACI salt), 0 R lost in any audit.** The mechanical baseline is not the human audit report (audit 6's five P statements carry no quote in its report and were reconstructed from the ask; audit 6 row 6 is graded at the regraded -26.9 crore). Tests: 7 in `test_retrieval_fix8.py`; `python -m pytest -q plugins/reality-data/tests/test_retrieval_fix8.py` (7 passed) and the fix 2-8 suites with `test_lookups_pilot3.py` (**140 passed, 1 skipped**).
- **T-242 retrieval fix 9 (26 Nov 2026, `plugins/reality-data/server/lookups_pilot3.py`, `server.py`, `plugins/reality-data/tests/test_retrieval_fix9.py`).** Retrieval audit 9's causes, fixed in the read-only lookups; no schema change and no rebuild. (1) **The row the page itself supports.** `_GUIDANCE_UPGRADED` marks the sibling a filing's quote calls its upgraded guidance (INDHOTEL FY27 15-17%) and `_GUIDANCE_STALE` marks one whose own quote calls its value the previously communicated one (12-14%); `_guidance_elect` sorts each metric+period group by (not stale, upgraded when a stale sibling exists, group target, quote evidence, not balance-of-year). `_GUIDANCE_FOREIGN` reads another entity from the quote's own possessive ("in line with Syngene's revised full year guidance") and `_guidance_demote_components` never keeps it as the company's, whatever the empty `entity` column says; the dropped row's alternative carries `entity` and `why_not_preferred`. `_guidance_subject_words`/`_guidance_quote_evidence` demote a row whose quote never prints the measure's own subject word (AYE's disbursement-growth remark tagged `aum_growth`) against a sibling that does. `_quote_scale_mismatch` (money rows) demotes a value the row's own quote cannot reproduce (AYE 75.97 crore against "AUM Sep-26 INR 7,597"), labelled `scale_mismatch: true` on the alternative; the same key sits in `kpi`'s election and `fact`'s alternative. (2) **An answer turn is not one sentence.** `pilot3_statements` splits an obs_fact statement / transcript turn into sentences (PDF line wraps normalised first), serves the best-scoring sentence as the turn's row and up to two more that carry an ask word the earlier ones do not (ARCIL "Other expenses were INR25 crores compared to INR18.3 crores" is its paragraph's last sentence), dedupes only identical sentences, and keeps the window at 25 rows -- the group rank is computed on the text the pre-split reply ranked, so no group gained or lost position. `_obs_statement_rows` reads a named call's statement to its end when the question's own words are given. The rank_terms/terms words weigh 1.5x the topic tag's, and "other" is no longer dropped from the ask words. (3) **Spelled-out metric names.** `_MEASURE_ALIASES` gains `return_on_equity -> roe`, `earnings_per_share -> eps`, `return_on_capital_employed -> roce`, `return_on_assets -> roa`, `net_interest_margin -> nim`, `gross_non_performing_assets -> gnpa`, `assets_under_management -> aum`. Evidence: `python -m pytest -q plugins/reality-data/tests/test_retrieval_fix9.py` (9 tests), the fix 2-8 suites and `test_lookups_pilot3.py` (149 passed, 1 skipped); the 192-row audit-6/7/8/9 replay (`python .tmp/replay_f9.py run --code <checkout>` then `compare`) against live main keeps **0 R lost in every audit**: audit 6 41R (unchanged), 7 35R -> 36R, 8 32R (unchanged), **audit 9 23R -> 32R** (+9), 0 X; the replay harness is the job-local `.tmp/replay_f9.py` (the audit-9 rows added to `replay_f8.py`, with a numeric token comparison and a printed-fragment target for a target said in words).
- **Tool-surface fixes, 4 Nov 2026 (T-049, graded re-answer; section O8).** `pilot3` is now a catalogued database — `catalog(db='pilot3')`, `schema(table, db='pilot3')` and `sql(db='pilot3')` resolve it (a `DB_SPECS` key the shipped `catalog_cache.json` predates is introspected on first use). `pilot3_fin` defaults to the consolidated statement when `basis` is omitted and labels `basis` on every row. `pilot3_sql` takes `max_chars` (default 400, hard cap 8000) for long page text. `pilot3_ratio` serves the new `opex_to_net_total_income_pct` row.
- **Answer check.** `reality_engine/pilot3/answer_check.py` measures how many of the 300 pilot questions the database answers through one lookup call each. Oracle: the newest `answers` row per qid in `D:\RealityEngine\sandbox\{kec,bajfinance,hindalco}_loop\<sym>.db`; the 251 rows whose status is `answered` passed the loop's checks and are the test set, and the other 49 are still mapped and called (`answered_no_oracle` when rows come back). Mapping is fixed rules, no model: the question text names one measure (alias table, then the store's own names for that symbol and period), the period (a question naming two periods asks for all of them) and the basis; documents, share price (`pilot3_sql` over `price_delivery`), a valuation date, a management statement (a call) or document text (otherwise), an announcement, shareholding (`quarter_end` from the question date) and the oracle's cited table break the ties. A derived question whose answer row cites its inputs asks for the derived name when the store holds it (`revenue_growth_yoy_pct` in `ratio_panel`), else for the cited measure. **Text questions (3 Nov 2026):** the keyword builder drops the company's own words (the symbol already scopes the search) and the ask-words, keeps 3+ letter words and fiscal labels (`FY26`, `Q1FY27`); the search call passes the document type the question names (deck / transcript / annual report), the question's fiscal period and a printed month window ("between July and October 2026", "July to September 2026", "in July 2026" -> `date_from`/`date_to`); a management-statement call passes `rank_terms` from the same words, the first period the question prints (the call it names) and `latest=true` for "in the latest call". The check asks both text tools for `LIMIT` = 50 rows per call (the same page size it already used for the measure tools), so a right page ranked 11th-50th still counts. A "sessions/day after its results" question that prints no date takes the results filing's `known_at` from `pilot3_docs` (only a filing after the named period end and within 75 days counts) and then builds the `price_delivery` query from it. A share-price date the market was shut for (31 March 2025 and 31 March 2026 were holidays) reads the last session on or before that day (`MAX(date) <= day`) and the reply carries `as_traded_on`; a price on each of two dates resolves both. A transcript question whose topic word no `lexicon/topics.yaml` tag contains (`price`, `growth`, `dividend`, `rating`, `volume`) passes it as `terms`, because `pilot3_statements(topic="price")` can never match. Each call points the lookups at `--db` (default `reality_engine\data\pilot3\pilot3.db`, via `REALITY_PILOT3_DB`) and runs `lookups_pilot3` directly, with `as_of` = the question's as_of or 2026-10-19; a question that says "as of <day>" uses that day as its cut-off and asks for the latest row.

  **The answer is graded, not its inputs (T-049 F, 4 Nov 2026).** The loop's `numbers[]` are often the inputs of a derived answer (two revenues for a growth, borrowings and net worth for a gearing, a price and a share count for a market cap) while the lookup returns the computed value, so no cited number matches and 111 of 300 read `mismatch`. For a question whose answer is derived (`derived_op`: the cited row's `method`/`formula` field when the loop writes one, else the question text: growth, CAGR, share, margin, ratio, market cap, difference, sum) the check recomputes the value from the oracle's cited numbers and from what the reply holds -- the ratio it returns, or the inputs it returns -- with the same formula (`derived_values`: growth = 100*(later/earlier-1), a fiscal year's four quarters summed when the rows are quarterly, share/margin = part/whole, ratio = numerator/denominator in the order the question names them, market cap = price x shares, trailing PE = price / the four quarterly EPS) and compares the two values with the loop's own tolerance (`gap_loop.checks`; bps, percent and a 0-1 ratio are the only conversions, no tolerance is widened). `compared_on` says which comparison decided the class (`derived` or `cited`); when the reply supports no derived value at all the cited comparison decides, because there was nothing to grade. A number matches when a returned row's value or quote carries it in the oracle number's period, with `gap_loop.checks`' money / percent / count normalisation plus half a unit of the oracle's last printed decimal; a **stored value** keeps the strict period test, while a number **quoted in a sentence** needs the same period too: `periods_within` (a quarter inside the year asked, "Q1FY27" for "FY27") exists but is not applied, because a grader is never loosened to raise a score (Opus at merge, 3 Nov; a Haiku re-run showed it moved 5 classes, 2 of them to `match`). The classes are `match` (every derived value / every number), `partial` (some of them), `mismatch` (rows, but the values disagree), `empty` (no rows), `answered_no_oracle` (the loop's own answer did not pass its checks; the call returned rows) and `no_tool` (no rule matched the question).
  ```bash
  python -m reality_engine.pilot3.answer_check --db reality_engine\data\pilot3\pilot3.db
  ```
  It writes `D:\RealityEngine\pilot3\ANSWERABILITY.xlsx` (one row per question: qid, company, question, the mapped tool and arguments, `class`, `compared_on`, `cited_class`, the oracle's numbers, the numbers returned, the derived values side by side, provenance = table / document + page / `known_at`; and a summary sheet with the counts per company, per tool and per comparison, and the commonest reasons for `no_tool` / `empty`) and `ANSWERABILITY.html` (stacked bar per company, per-tool table, every question; no external script). `cited_class` keeps the old cited-number comparison on every row, so the change hides nothing.
- **3 Nov 2026 state, text tools raised on the rebuilt database (19:10, RapidOCR text in).** Baseline on that database: 114 `match`, 40 `partial`, 91 `mismatch`, 7 `empty`, 48 `answered_no_oracle` of 300; the text tools were the weakest (`pilot3_search` 12 match / 24 mismatch of 62, `pilot3_statements` 2 / 21 of 34). After the changes above (extractor reading the pilot3 pages, speaker/role patterns, search and statement ranking, keyword builder, price holidays, KPI order): **131 match**, 48 partial, 69 mismatch, 3 empty, 49 answered_no_oracle with strict periods (the worker's 133 / 51 / 64 counted quotes from a quarter inside the year asked); per tool `pilot3_search` 20 match / 10 partial / 12 mismatch (was 12 / 6 / 24), `pilot3_statements` 7 / 8 / 8 (was 2 / 0 / 21), `pilot3_kpi` 39 (was 33), `pilot3_sql` 13 match and no empty (the three 31 March holiday questions now read the last session), `pilot3_fin` 33 and `pilot3_ratio` 18 (unchanged). Per company: KEC 46 match (39), BAJFINANCE 49 (43), HINDALCO 38 (32). The 24 search and 21 statement baseline mismatches: 13 moved to `match`, 9 to `partial`, 23 remain (`right page returned but the number is outside the 420-char snippet`, `right page outside the top 50`, `topic/terms filter`, `absolute-INR results line`); none is absent from every page of the database, so the stop rule did not fire. Earlier baselines: 72 match / 33 partial / 111 mismatch on the pre-derived-grading copy; 99 match with the KPI pages.db fix alone.
- **4 Nov 2026, the five KPI defects of the hand-read grade (T-049).** On a copy of `pilot3.db` rebuilt with `--part kpi` (all four OCR DBs plus `ocr_textrec`) and `--part stores`: **134 `match`**, 48 partial, 67 mismatch, 2 empty, 49 answered_no_oracle — was 131 / 48 / 69 / 3. Six questions moved up (`BAJFINANCE027` AUM split partial→match, `HINDALCO004` empty→match, `HINDALCO052` FY26 cash flow mismatch→match, `HINDALCO096` partial→match, `KEC095` mismatch→match, `KEC097` partial→match) and two moved down (`BAJFINANCE045` match→partial, `KEC028` match→mismatch): both ask for a trend, and the `pilot3_kpi` reply is still filled by a measure's 50 oldest highest-tier table rows before the FY25/FY26 rows now stored (the window is 30x but the reply cap is 50); the store side is right (quarterly GNPA with its Q4 labels, order intake FY26 25,280 / FY25 24,689). Per tool `pilot3_kpi` 41 (was 39), `pilot3_fin` 34 (33). Rows: KEC 7,179 / BAJFINANCE 19,084 / HINDALCO 10,950. `test_pilot3_kpi.py` now collects 40 tests: 34 pass and 6 pre-existing `tmp_path` tests error at fixture setup in this DSH sandbox (pytest's temp root is denied); the tests added across the 4 Nov passes cover each defect, including the day-as-year and period-start rules.
- **4 Nov 2026, the three data defects of the MCP re-answer grade (T-049 review).** Full rebuild on a copy of the live database (`--part all`): **134 `match`** (unchanged), 49 partial (48), 66 mismatch (67), 2 empty, 49 answered_no_oracle; one question changed class, `HINDALCO042` mismatch→partial (`pilot3_kpi`), and no match was lost. The same run changed: `doc` 3 KEC transcript filing dates raised to their call date; `kpi_series` 39,773 → 37,985 rows with zero Q1FY27 rows from documents known before 2026-04-01 (24 before) and zero Q1FY28 / Q3FY28 / Q3FY29 rows; `guidance` 660 → 332 rows with no net-debt-as-interest-cost row and no share-of-supply row. The two empty rows are the same two as before (`HINDALCO024` alumina production, `KEC026` international order-book share — neither is stored). `--part all` also re-read the stores, so `fin_annual_line` lost two HINDALCO `company_stated` `net_debt_to_ebitda` rows (3,213 → 3,211) that the current `statements.py` no longer extracts; no question's class moved on that.
- Test: `reality_engine/tests/test_pilot3_answer_check.py` (25 tests on the fixture pilot3 database and fixture sandbox: one question per class, plus a growth whose oracle cites two revenues while the reply returns the growth %, a share over two cited order books, the `terms` fallback for a topic the tagger never emits, the results-date rule, the 31 March holiday price query, the keyword/date-window builder and the quarter-inside-year text rule). With `plugins/reality-data/tests/test_lookups_pilot3.py` (24 tests, all pass; the MCP stdio one skips only inside a sandbox that blocks child-process pipes) the acceptance command `python -m pytest plugins/reality-data/tests reality_engine/tests -q -k "pilot3 or lookups"` selects the pilot3 and lookup suites (195 tests on 4 Nov 2026). `reality_engine/tests/test_pilot3_kpi.py` has 28 tests (transcript source, composite titles, OCR name slips, call-period forms). The reality-data MCP must be restarted (`/mcp`) for a session to see the nine `pilot3_*` tools.

### O6. pilot3 guidance extractor and `pilot3_guidance` (T-049, 4 Nov 2026)

The MCP-only answer run's hand-read grade found the same hole in 10 of 17 wrong answers: the call or deck text that holds the guidance is in `doc_page`, but `pilot3_statements` / `pilot3_search` did not surface it, so the answerer said "no guidance given". `reality_engine/pilot3/guidance.py` (new; no model, no OCR, no network) closes it with a table of forward targets and a tool that answers them directly.

```bash
python -m reality_engine.pilot3.guidance --out <db> [--symbols KEC,BAJFINANCE,HINDALCO] [--limit-docs N]   # ~7 s on the 3 Nov db
python -m reality_engine.pilot3.guidance --out <db> --sample 40 --seed 7                                   # hand check: N random rows with their sentence
python -m reality_engine.pilot3.build --out <db> --part guidance                                          # in --part all after extract
python -m pytest reality_engine/tests/test_pilot3_guidance.py -q                                          # 43 tests
```

- **Table** `guidance` (DDL in `schema.py`, indexes `ix_gd` on symbol+metric+period and `ix_gd2` on symbol+said_on): `id`, `symbol`, `isin`, `metric`, `target_period`, `low`, `high`, `unit`, `direction` (up/down/flat), `said_on` (the filing date), `doc_key` (the ticket's `doc_id`; the column is named like every other pilot3 table), `page`, `quote` (the exact sentence), `speaker` (a transcript), `known_at`, `known_at_source`, `revision_of`, `extractor_rule`. One row per target per date: a target restated on a later call has its own `said_on` (that is what `revision_of` links), while the BSE/NSE copies and the several pages of one document collapse onto one row — the run key is `(symbol, metric, target_period, low, high, unit, said_on)` and the first document in `known_at` order supplies the page and the earliest knowledge.
- **Input.** The database's own `doc_page` for transcripts, decks, results files and press releases (annual reports and announcements are not read: they are backward-looking and would swamp precision). Transcripts are read through `transcript_statement`, so only management sentences are stored (analysts and the moderator are already excluded), with the tested speaker, role and `call_period`; decks/results/press releases are split into sentences (a bullet marker `▪•❑●` starts a new one) and keep the exact page slice. A sentence over 400 characters is a table or chart blob, not a sentence, and is skipped.
- **A sentence is stored only when it has all four of:** a number (percent range `12% to 15%` / `8-8.5%`, basis-point range, currency range `INR20 crores, INR25 crores` (only next to maybe/around/between/another), single value, or `$250 a ton`; T-105 adds a count range in millions, `60 million to 62 million` / `18 MM to 20 MM`, both numbers carrying the word, unit `mn`); a guidance cue (`guidance|guided|corridor|target|estimate|expect|anticipate|should be|would be|will be|going to|going forward|outlook|talking about`, plus T-105's commitment phrasings: `on track|confident|comfortable|clear … to deliver|achieve|reach|add`, `should deliver`, `we'll lower|raise|cut … to`) in the sentence -- or, for a range only, in the 300 characters before it, which is where the analyst's question ("what is the guidance on revenue, EBITDA and order intake?") sits; a metric word in the sentence or within about 300 characters before / 150 after; and a target period. The number taken is the first numeric candidate after the nearest cue, so "costs went up 5% Q1 to Q4 ... expecting another 5%, 6%" takes the forward pair, not the measurement. A metric word inside the sentence must be within 150 characters before the number (or 40 after, measured from the number's own end since T-105, so "a 25 to 40 basis point improvement … on opex-to-NTI" keeps its metric) -- that is what rejects a chart's tick labels; a metric word only in the question may be further away. A sentence with more than five numbers is a chart axis or a table line, not a sentence, and is skipped (`chart_blob`).
- **A target said in words is a row without a number (T-058, 4 Nov 2026).** Ten real guidance sentences were held in `transcript_statement` with no `guidance` row, because they carry no figure: "we expect high single-digit consolidated top line growth for FY27", "the provision coverage will be in the 70s, mid-70s or higher", "we expect the margins to remain flattish", "full year '27 will be ahead of full year '26". `worded_row()` writes them with `low` and `high` **NULL** — no number is invented, "high single-digit" is never 7% — `unit='pct'`, the direction read from the word (`ahead of` / `better than` / `or higher` → up, `flattish` / `in the guided range` → flat, `WORDED_MOVE` / `WORDED_UP` / `WORDED_DOWN`) and the exact quote. It requires the cue, the metric **named in the sentence itself** (never only in the question: a bare "the guidance of 14% to 15%" is the numeric path's), a magnitude or comparison word, and it refuses a reporting verb, an actual's shape, a hedge, a macro forecast, a sentence that declines to guide (`NO_GUIDANCE`: "we do not give forward guidance"), and a metric not stated in percent. `checkpages` skips a both-NULL row (it proves no page number). Test: `test_a_worded_target_is_a_row_without_an_invented_number`, `test_the_worded_families_and_the_three_sentences_that_must_stay_out`.
- **The metric a sentence does not name (T-058).** A company flagged `lender: true` whose sector is not nbfc/bank/banking (a life insurer) keeps its "margin" as `ebitda_margin`; before, it was mapped to NIM and then refused, so every SBILIFE margin row was lost. A bare "the guidance of 60% CAGR" is `revenue_growth`, while an "EBITDA CAGR" / "profit CAGR" is not (`NON_REVENUE_CAGR`); `provision coverage`, `NOV` / `net order value` and "per day per store" are `other`; "we are saying we will get to" is a cue; `full year '27` names its period (`FULL_YEAR`); "guidance" alone cues `other` (`OTHER_CUE`); and a list of example values ("some 25 basis points, some 100 basis points") is not a target (`EXAMPLE_LIST`). Test: `test_a_cagr_is_the_top_line_and_a_store_kpi_is_other`, `test_an_insurers_margin_stays_a_margin_not_a_nim`.
- **The metric must be the target's subject** (`subject_ok`, T-049 review 4 Nov 2026).  The hand check found a net-debt sentence stored as an interest-cost target and a share of supply as an EBITDA-margin target, both because the metric came from the question and any plausible number from the answer.  Now: (a) a share of a total ("60% of our supply", "25% of turnover", "13% share") is never a margin, a level or a rate, only `other`; (b) a percent change is not a percent level ("a 10% reduction in the interest cost" is not interest cost 10%), and no non-growth metric takes a number the sentence itself calls a growth ("we grow at 15%" is not a 15% margin) -- the growth metrics are the one class where the rate is the target; (c) when the sentence names a metric, the chosen metric must be one of them; (d) when it names none (an answer to "what about the interest cost?"), the sentence must itself be a forward statement, the question before it must name the metric, and the number must not have another subject of its own (net debt, borrowings, order book, turnover, supply, cost, a run rate) on either side.  A past measurement that used to leak (`already at`, `had estimated`, `we did`, `they had`, `run rate`) is now a past marker.
- **Metrics** are the ticket's twelve plus T-105's three, in this priority: `nim`, `credit_cost`, `aum_growth`, `ebitda_per_tonne`, `order_intake`, `project_capital_cost` (a project's whole capital cost, T-056), `project_capital_spent` (the spend so far on it, T-056 review: emitted beside the total with the period the sentence names, never read as a candidate from a sentence pattern, so it can never pass as a year's capex), `capex`, `interest_cost`, `cost_of_production`, `revenue_growth`, `ebitda_margin`, `new_loans` (unit `mn`/`count`), `new_customers` (`mn`/`count`; "adding … customers to the franchise" too), `opex_to_nti` (`pct`/`bps`, "a 25 to 40 basis point improvement … on opex-to-NTI"), `other` (a share or structural statement ranks last whatever text it came from). BAJFINANCE's "margin"/"margins" is its NIM; a credit-cost sentence that only names GNPA/NNPA is asset quality, not credit cost; a number must be plausible for the metric and unit (a 70-75% "margin" is a share of PBT, a 20% interest cost in Brazil is a market rate, a margin above 50% is rejected). A "margin" is mapped to NIM only for a lender whose sector is a bank or NBFC (T-058: an insurer keeps `ebitda_margin`).
- **Periods.** Explicit `QnFYyy`, `HnFYyy`, `FYyy`, `FY 2026-27`, `fiscal '27` first, in the sentence then in the question. Otherwise the document's forward year: a Q1-Q3 call/deck guides its own fiscal year, a Q4 call or Q4 results filing guides the year after (a Q4 earnings call discusses the year ahead), so KEC's 18 May 2026 "for the year" row is FY27 and its 30 Jan 2026 row is FY26. A bare "Q2" maps to the next quarter with that number after the call's own ("Q1" in a Q4 call is Q1 of the next year), and a quarter preceded by versus/from/than/against is a comparison base and skipped ("5% versus Q4" names no target quarter). **T-105 adds the horizons `medium_term` and `long_term`**: "that's just medium term, we maintain a guidance of 20% to 25%" and "the longer-term growth guidance of 23% to 25%" are real corridors but not a fiscal year, and the Q2 FY27 call states FY27 26-27%, a medium-term 20-25% and a longer-term 23-25% together; labelling them FY27 would let one overwrite the other.
- **Precision rules, T-056 loop 3 (4 Nov 2026), a hand read of all 136 rows.** Nine wrong-row families are now filtered, each with the rule that removes it: (A) a bare quarter in a backward-looking phrase is not the target period — `PAST_Q` ("Q1 results", "Q2 performance", "in the Q3 level", `revenues`, `profit`, `sales`) and a reporting verb behind it (`PAST_VERB`) make "Q2" context, so a Q1FY27 call's "Q1 results ... guidance 1.5% to 3%" is FY27, and the explicit period label nearest the target number now wins (the sentence's own "FY26" over a "Novelis Q3FY26 Earnings" heading printed 90 characters later); (B) "next year" is the year after the document's, not the document's own — a Q2FY26 call's "next year ... INR11,000 crores" is FY27, a Q4FY26 call's "this year ... next year will be INR15,000-17,000" is FY28, "the coming financial year" said 2026-10-28 is FY28, and a period label in the question that is already over is skipped ("we were 12% to 15%" in Aug 2026 is FY27, not FY26); (C) a reported result quoted against the guided range is dropped (`GUIDED_ACTUAL`: "at 23.3% was within the range we guided", "midpoint of the guidance"; `REPORT_BASIS`: "this is how we will report"); (D) an amount spent to date is an actual, blanked before the range parser (`ACTUAL_SPEND`: "$5 billion – $2.7 billion capital expenditures spent" is not a 2.7-5.0 range); (E) a project's whole capital cost is `project_capital_cost`, one row per document, while a year's capex stays `capex`; (F) `nim`/`credit_cost` are read only for a profile company with `lender: true` and sector nbfc or bank (an insurer's growth is not NIM), a segment or business named in the company's `dimensions` before the number stays out of a company metric (`segment_subject`), and `other` needs its guidance word in the number's own clause with no other noun owning it (`other_cued`: an L1 position, an order-book exposure, gross debtors and a fire impact are not targets, "I am targeting ... INR100,000 crores" and "fixed versus variable would be roughly 50%" are); (G) a sentence that ends in a question mark is never a target (a rhetorical "..., okay?" tag excepted), and a transcript page without statements tracks the page's own "Name:" labels across sentences and drops a sentence only when the moderator introduced that speaker as a questioner (`ANALYST_INTRO`, T-166); (H) an INR amount with no unit word in a crore-scale money metric is `inr_cr`, a running header ("KEC International Limited August 11, 2026 Page 14 of 23") is cut from the sentence, and a number that is a comparison base ("against INR5,000 crores, which we got this year", "INR2,500 crores last year") is not the target; (I) the run dedupes on `(symbol, metric, period, low, high, unit, said_on)` — the same date+values from BSE and NSE or from two pages is one row — without dropping a later date's restatement.
- **The 4 Nov review, a second hand read of all 69 rows (8 wrong, 7 rules now).**  An "impact of X on <metric>" sentence is an effect, not a level (`IMPACT_OF_ON`: "the impact of Optimum Healthcare … on operating margin will be approximately 0.7%"); a hedge is no target (`HEDGE`: "whether it will be 25 or 50 basis points, difficult to quantify"); a spend said in the perfect is past (`PAST_ONLY`: "we have been spending around INR250 crores") while "we have been talking about 8% to 8.5%" is still guidance; a place's share of a split total (`PLACE_IN`: "INR1,000 crores in Orissa and INR600 crores would be in MP") and a market's growth (`MARKET_OWNS`: "China is a large, growing market … 5-7% growth") are not the company's number; a share of a combined business is a share (`SHARE_NOUN`: "the total revenue would be 27% of a combined business"); and "remains at ~$500/t" is the actual when no guidance word comes before the number, while "the AUM growth estimates of AUM remain at 24 to 25%" keeps its row (`REMAINS_AT`, checked against the nearest cue).  The spend family D masks now has its own row: `project_capital_spent`, low = high = the amount, unit `usd_bn`/`inr_cr`, `target_period` = the period the sentence names ("end of FY26" → FY26, "end of Q1FY27" → Q1FY27, "end of Q3FY26" → Q3FY26), same quote and same dedupe key.  One leftover loop 3 reported was settled by T-062: "the cost of production in the Q2 level" now carries `Q2FY26` (the quarter the sentence names, from the filing's own fiscal year), and `checkpages` still holds 145 / 314 because it matches the value and the page, not the period.
- **Kept out:** macro forecasts (GDP, inflation, IMF, repo, "global", "ex-China", CY24) unless the sentence also names a company metric; past measurements (`achieved`, `stood at`, `was around`, `last year`, `grew by`, `improved by`): the number must not sit before every cue, and a sentence with a past marker needs its own explicit forward period ("last year would be 7.5%" is not a target); **a reported quarter's cost** (4 Nov 2026: `down 9% YoY`, `was impacted by ... $54 million`, `came in at $506` — a level that was measured, not guided); **the rate of a tariff or duty** (`RATE_OF`: "232 aluminium tariffs at 50%" is not a 50% margin); facts shaped with today/currently/as of/backlog/market share for `other`; a GNPA/NNPA actual near the chosen number; and a metric word that is far from every number. **T-062 (4 Nov 2026)** adds: a present-perfect movement (`PAST_ONLY`: "yield on assets have come down … 30 basis points") is a measurement; a change ("Reduction of 0.75% to 1%", "a 1% point margin accretion") is the size of the change, not a level (`DELTA_NOUN`, `PCT_CHANGE`); a number taken out of a stated total is a slice, not the total (`SLICE_OF`: "out of INR30,000 crores … INR20,000 crores"); a list of labelled percentages is a customer/business mix, not `other` ("salaried is about 40%, business would be about 34%"); "in the Q2 level" is that quarter of the filing's year (`Q_LEVEL`) and "in the next quarter" the quarter after the call's own (`NEXT_Q`); and a growth sentence owns its number (`subject_ok` reads the whole sentence when the metric's own word is not in it), while a life insurer's IRP/APE is its top line.
- **T-105 (8 Nov 2026): the Q2 FY27 call's targets, the horizon labels and the current row.** The Bajaj Finance call filed 2026-10-23 produced no `guidance` row, so a model answering "what is the FY27 AUM growth guidance" fell back to the April deck's 22-24% instead of the call's 26-27%. The fixes, each in `reality_engine/pilot3/guidance.py`: the `_CUE_V2` commitment phrasings ("on track to deliver", "we remain comfortable … to deliver", "we are clear about adding", "we should deliver", "we'll lower … to"); the count range parser `R_MN_RANGE` and the `new_loans` / `new_customers` / `opex_to_nti` metrics; and the reading of a metric the sentence does not name — a **lender's** unqualified "growth" is its AUM growth (26-27% stated in answer to "what would be the growth guidance"), taken from the sentence or from the previous management statement on the page (`prev`, transcript statements only) and recorded as `guidance_cue_v2_context`. Three guards keep that reading precise: a growth of a line we do not hold as a metric ("fee income growth", "ROA"), a "this number" that borrows its subject from an earlier paragraph, and a previous statement that is not itself forward guidance. `extractor_rule` says which rules made a row: `guidance_cue_v1` (the old rules alone), `guidance_cue_v2` (a v2 cue, one of the new metrics or the million-range parser) and `guidance_cue_v2_context` (the metric is not named in the sentence). On the scratch copy of BAJFINANCE, ETERNAL, INFY the call now yields `aum_growth` FY27 26-27, `medium_term` 20-25, `long_term` 23-25, `new_loans` 60-62 mn, `new_customers` 18-20 mn and `opex_to_nti` 25-40 bps; the five past/hypothetical sentences (AUM grew 26.5%, new loans grew 11%, cost of funds came down, "in a year, we may grow 27%", "Q2 was 10-12 bps lower") stay out. **The tool now serves the current target**: `current_rows()` drops a row when another row of the same symbol, metric and target period comes from a different document with a later `known_at` (already cut at `as_of`, so a row the day could not see never supersedes one it could), keeps every row of the newest document (a call can give two) and puts `superseded_rows` on each kept row; `history=true` returns every row as stored. Files: `reality_engine/pilot3/guidance.py`, `reality_engine/pilot3/queries.py` (`guidance_rows(…, history=False)`), `plugins/reality-data/server/lookups_pilot3.py` (`guidance`), `plugins/reality-data/server/server.py` (`pilot3_guidance(history=)`), `reality_engine/tests/test_pilot3_guidance.py`, `plugins/reality-data/tests/test_lookups_pilot3.py`.
- **T-166 (10 Nov 2026): the outside forecast, the analyst and the two noise shapes.** The held audit found the table serving other people's forecasts as company guidance: Chola's 19-21% AUM guidance was ICRA's housing-finance industry outlook (management guided 22-23%) and BEL carried a 25-31% "variability" band and an "INR120-plus million" export target read as 120 crore. `guidance.py` now has `external_forecast(sentence, previous)`: a named agency/research house/industry body in the sentence (`EXTERNAL_SOURCE`, `CARE_RATINGS`, `AS_PER_EXTERNAL`), or an industry/sector forecast shape (`INDUSTRY_FORECAST`: "the sector is expected to …", "HFCs is expected to …", "NBFCs likely to grow"), rejects the candidate; the sentence **before** it counts only when the candidate names no company actor, so a rating-affirmation boilerplate followed by "we expect 15% growth" keeps the company's row (real Chola sentences are the fixture). On a transcript page without statements the page's own speaker labels are carried across sentences (`SPEAKER_LABEL` between sentences, `INLINE_SPEAKER` for a label printed on the text line — the old plain `find` missed every wrapped sentence), and a speaker the moderator introduced as a questioner (`ANALYST_INTRO`, "from the line of Umesh Raut") is skipped, as are statement rows whose role is analyst/moderator/unknown. The BEL analyst question ("… order inflow guidance of INR27,000 crores …") is the test. Two noise shapes go to review: an `ebitda_margin` range wider than five points (`wide_margin`; T-187 later keeps one the company itself calls a band of variability) and an order-intake value below 1% of the company's own largest `kpi_series` order intake (`order_intake_scale`; annual revenue as the fallback, `company_scale_cr`), which removes BEL's 120-crore row. An outside forecast is dropped, not labelled: no `source_kind` column, no schema change. Dry run on copies of p20/u8/q12 with the HEAD extractor vs this code: p20 175→169, u8 140→134, q12 276→268 rows; 28 removed (10 outside forecasts, 10 analyst questions/restatements, 2 wide margin bands, 1 order-intake unit slip), 0 agency/industry-forecast quotes left, no management target lost (rekeys listed separately). Tests at the round-1 cut: **36 passed** (round 4 above takes it to 40).
- **T-166 round 4 (10 Nov 2026): the clause, the real table, the past figure, the speaker.** The round-1 version was right on 27 of 28 removals but lost ADANIPORTS' FY26 revenue 36,000-38,000 because the same page blob prints India Ratings; rounds 2-3 lost 14 targets and added 36 junk rows. Four rules now, all in `reality_engine/pilot3/guidance.py`: (1) **the number's own clause owns it** — `_clause()` bounds a candidate at sentence/bullet separators and at a table's own start ("FY26 guidance", "Parameter"), and `external_forecast(sentence, previous, pos)` checks only that clause for a named agency; an industry/market forecast shape still rejects the sentence's numbers, and a clause that names guidance/target/parameter is the company's own table. ADANIPORTS' "India Ratings … reaffirmed … FY26 guidance Parameter … Revenue 36,000-38,000 Cr" is the fixture, ICRA's 19-21% still drops. (2) **A guidance table is read as a table only when it is one** (`table_targets`): each of at least two Revenue/EBITDA/Capex labels sits beside its own amount (`TABLE_GAP` allows only punctuation, a "(₹ Cr)" parenthesis or a footnote digit; `TABLE_AMOUNT` reads a currency range, a bare comma amount or a single value), the block says guidance/guided/target/parameter, and it names its FY ("FY26 guidance"); each row takes its own metric (`revenue`, `ebitda`, `capex` — added to `METRIC_UNITS`) and the table's FY. Prose that merely mentions two labels ("Revenue and EBITDA guidance at ₹36,000-38,000 Cr and ₹21,000-22,000 Cr") is not a table, and the OCR "Rs 18.800-18,900" is rejected as a 1000x span. (3) **A past figure is a measurement, not a target** (`past_figure`, per number, so a target in another clause survives): the value after "improved/rose/grew … to" and its "from" base, a "have spent/spent" amount, "had guided/targeted", "used to be", an "achieved N% of our guidance", and the value before "against target of" (the target after it is the row). (4) **A speaker belongs to a transcript** — a deck's slide title ("International Ports", "Solid future outlook", "Capex") is now None, and when two copies of the same target occur, a duplicate statement row with a speaker fills the first copy's empty speaker (BEL's "Management" kept, not lost). Measured on copies of p20/u8/q12 against a fresh pre-T-166 run: 175→180, 140→133, 276→269 rows; 36 removed (the 7 ADANIPORTS table rows come back as `revenue`/`ebitda`; outside forecasts, analyst questions, past figures, wide bands and unit slips are the rest) and 27 added (the ADANIPORTS FY25/FY26/FY27 guidance tables, BEL's 4,500-crore component orders, APLAPOLLO's volume statements, SAIL's planned capex). Independent DeepSeek review (job 20261110T104653Z-69e3cace) against the pre-T-166 run: 0 management targets lost, 1 junk row added (EDELWEISS FY17 product-mix margin), 0 speaker regressions, 3 new wrong speaker names on previously empty fields (ADANIPORTS p2 Rahul Agarwal, POWERGRID 7.9-lakh analyst, APOLLOHOSP 620-bed analyst), APLAPOLLO FY27 20% volume guidance keyed revenue_growth, ADANIPORTS p52 "11%-16% growth guidance" missed because a table match ends the sentence; stores and diff in `D:/RealityEngine/v2/review/t166_r4/`; every difference is graded in `D:/RealityEngine/v2/review/t166_r4/r4_diff.md`. Tests **40 passed** (four new: per-clause agency, real table, past figures, slide-title speaker). **Round 3's `_table_block` (any sentence with two of the three label words) is gone**: it fired on prose and produced 18.8-18900, 1000-26000 and 36,000-38,000 as EBITDA with Q4FY26 periods.
- **T-187 (11 Nov 2026): the four targets round 4 lost, and gross margin is not an EBITDA margin.** The 11 Nov u8/p20 rebuild with the round-4 code dropped four management targets the live stores held — BEL FY27 `ebitda_margin` 25-31, CIPLA FY24 `ebitda_margin` 23-24, INDHOTEL FY26 `capex` 1,100 and APOLLOTYRE FY27 `capex` 1,200-1,300 — and still stored BEL's gross-margin numbers as `ebitda_margin`. Three rules in `reality_engine/pilot3/guidance.py` close it, no company name in code. (1) `VARIABILITY` keeps a wide `ebitda_margin` range when the company calls it a band of variability ("we have variability of 25% to 31% EBITDA margins"), while the plain >5-point range (the 18-25% fixture) stays out. (2) `restated_guidance`, called by `past_figure` for a `HAD_TARGET_PRE` hit, keeps the number when the past phrase restates the guidance: `RESTATED_RANGE_PRE` ("which was a range of 23% to 24%" after "had guided"), `SPENT_PRE` with a `GUIDE_WORD` before it ("we have guided in the press release that … we have spent … INR 1,100 crores"), and `USED_TO_BE_PRE` with `ANNUAL_LEVEL` ("our annual CapEx has used to be for India, INR 1200-1300 crores"); "2022, we used to be around Rs.20,000" and "we have spent Rs. 4,200 crores in H1" stay measurements. (3) `gross_margin_owns` removes a number from the `ebitda_margin` options when the last margin phrase before it is gross ("Gross margin … 42% and EBITDA margins … 23%" gives 42 to the gross margin and keeps 23), when it sits right before "gross margin" ("5% to 10% better gross margin"), or when the same value is stated as a gross margin in the sentence or the 250 characters after it ("we end up with a gross margin of 42%"); no `gross_margin` metric is added, so the row is dropped, not re-keyed. Rebuilt on copies of the 11 Nov u8/p20 stores: the four rows are present, and every gone live row is a rightly-removed class (u8 **21 gone / 10 added**: BEL's 4 gross-margin rows, its 120-crore unit slip and its 27,000-crore analyst question, Chola's 13 CRISIL/ICRA/industry `aum_growth` rows, CIPLA's and Tata Consumer's gross-margin rows; p20 **4 gone / 31 added**: ADANIPORTS' 3 "capex" rows that were the revenue/EBITDA guidance, now keyed `revenue`/`ebitda`/`capex` by the table reader, and PIDILITIND's gross-margin 50 — key `symbol, metric, target_period, low, high`), and the added sets are the round-4 rebuild's own, unchanged, so no CRISIL/industry or analyst-question row comes back. Tests 43 passed (`test_t187_the_four_management_targets_are_restored`, `test_t187_gross_margin_is_not_an_ebitda_margin`, `test_t187_the_three_rightly_removed_classes_stay_out`, and the reworked `test_a_variability_band_is_a_target_and_a_plain_wide_range_is_not`).
- **T-242 (26 Nov 2026): audit-9 store-data fixes in `reality_engine/pilot3/guidance.py`.** (1) `is_superseded_number` flags a range under a `SUPERSEDED_CUE` (`previously communicated`, `earlier guidance`, `exceeding our ... guidance`, `revised up/down ... from`) with a `_superseded` `extractor_rule` suffix (and `pick_number` prefers non-superseded options when one sentence carries both); `revisions()` links same-document upgraded rows' `revision_of` to the superseded row, and `current_rows()` drops superseded rows beside an active sibling of the same timestamp/document. (2) `_cue_entities` in `sentence_entity()` resolves possessive (`<Name>'s`) and `at <Name>` cues naming a non-company entity before the number (and post-number `at <Name>` or `<Name>'s ... guidance/target/outlook` when no prior scope sits before the figure), setting `entity_unsure=1` when only a possessive cue exists and `0` for `at <Name>` or store-proven entities. (3) `is_pct_split` drops sentences with >=3 single percentages summing to 95–105 under a `SPLIT_CUE` (`split/share/mix/contribution` or `of revenue/sales`) so revenue/sales splits are not stored as growth targets. Tests in `reality_engine/tests/test_pilot3_guidance.py`.
- **Chain.** After a symbol's rows are written, `revisions()` links each row to the previous row of the same metric+period from an earlier document (ordered by `known_at`), so the MCP row carries `previous` (low/high/said_on/direction) and `changed`.
- **State, T-062 on the pilot10 work copy (4 Nov 2026, all ten companies rebuilt).** **90 rows**: BAJFINANCE 6, ETERNAL 11, HDFCBANK 1, HINDALCO 31 (5 of them `project_capital_spent`), HINDUNILVR 3, INFY 15, KEC 13, SBILIFE 5, SUNPHARMA 5; MARUTI has none (its five transcripts are one-page cover letters and its four `deck` documents are the integrated annual report and ESG pages, which state no forward financial target). The keyed targets the T-049/T-056 tickets list are all still found: KEC revenue growth 12-15% FY27, margin 8-8.5% and 7-7.5% FY26 with the cut linked, 50% of the order book fixed/variable, the INR20-25 crore interest cut per quarter, the INR30,000 crore order-intake target; BAJ NIM moderation 10-15 bps FY27, credit cost 1.45-1.60% FY27, AUM growth 22-24% FY27; HINDALCO cost +5% Q1FY27 and +5-6% Q2FY27, downstream EBITDA $250/t FY27. The four wrong rows T-062 named are gone or right: SBILIFE's 14-15% row is `revenue_growth` (its individual APE growth; the margin 26-28% rows stay), MARUTI's customer profiling list is not a row, KEC's INR20,000 crore slice of the INR30,000 crore order intake is gone, and HINDALCO's Q2 cost 3-4% row carries `Q2FY26`. `checkpages run` holds the fixture's 145 / 314 (KEC 29, BAJFINANCE 59, HINDALCO 57) and A1 is 709/898 (every company level; the 694/898 figure in the T-058 note was the smaller database before the added documents). The hand read with seed 20261112 (every row of the small companies, 20 of HINDALCO's 31) reads all right; nothing is left unresolved. The live `reality_engine\data\pilot3\pilot3.db` still needs `--part transcripts` and `--part guidance` (plus `docs_collect --symbols KEC` in the wrapper) before sessions see this. **T-105 (8 Nov 2026) on the scratch copy** (`D:/RealityEngine/pilot10/scratch/t105_dsh.db`, built from pilot10 with `python -m reality_engine.pilot3.guidance --out <db> --symbols BAJFINANCE,ETERNAL,INFY`): 32 → 42 rows (BAJFINANCE 6 → 16, ETERNAL 10 → 10 with one row's period relabelled `Q2FY27` → `long_term` — the "over the longer term … three-year 60% CAGR guidance" sentence, whose old label was the filing quarter — and INFY 16 → 16); 11 new rows, each hand-read as a true target, and no other v1 row changed. The call filed 2026-10-23 now holds AUM growth FY27 26-27, medium_term 20-25, long_term 23-25, new loans 60-62 mn, new customers 18-20 mn and opex-to-NTI 25-40 bps. The live pilot10/pilot3 stores still need `build --part guidance` and an MCP restart.
- **Precision before the loop-3 rules, 40 random rows of a 332-row build (seed 7, 4 Nov 2026, after the T-049 subject rules):** 28 state a forward target cleanly and 12 do not: a past measurement restated ("we laid out as we got to the $525 ... in the 4th Quarter as we have guided", "9-month revenue of 24% Y-o-Y"), a deck line that prints a total cost and a spend in one dash ("$5 billion – $3.2 billion capital expenditures spent"), a generic or conditional level ("generally, margins would be around 8% to 10%", "if it will decline it will be 5 to 7%"), a two-part guidance read as one slice ("H1 6% and H2 8% and overall 7%" stored as 6%), a share read as growth ("20% of the entire SAE"), and a bare answer with no subject in its own sentence. The loop-3 rules remove the dash line and the guided-range actuals; the ceiling is still a sentence with two quantities or a question whose metric is not the answer's; the upgrade path is a tagged sentence classifier, not wider cues.
- **MCP tool.** `pilot3_guidance(symbol, metric=None, period=None, as_of=None, limit=12, history=False)` in `lookups_pilot3.py`, registered in `server.py`: `metric` is a word (`margin` -> `ebitda_margin`, `loans` -> `new_loans`), `period` goes through `norm_period` (FY27, Q2FY27; the horizon labels `medium_term`/`long_term` are served by the default call), rows are newest first and every one carries the target, the quote, the speaker and provenance (document + page, `known_at`); by default only the current target of each metric+period is returned (the older row is dropped, the kept row carries `superseded_rows`), `history=true` returns the whole chain; `as_of` drops later and undated rows and only lets a row known by that day supersede; a miss lists the metrics held, reports a target the checker quarantined under `held_quarantined` (never as the answer) and serves guidance held only in `obs_fact` with `source='obs_fact'` (T-242 fix 6). The server instructions route any guidance/outlook/target/corridor question to it first, and `pilot3_sql` lists the table. The live `reality_engine\data\pilot3\pilot3.db` (and pilot10's) needs `--part guidance` (or `--part all`) and an MCP restart before sessions see it.
- **Extractor limits.** Transcripts only when `transcript_statement` has the document. A transcript whose pages built but whose statements did not is read by the generic sentence splitter, which tracks the page's own "Name:" labels across sentences (a label on its own line between two sentences, or a label printed on the text line) and drops a sentence only when the moderator introduced that speaker as a questioner (`ANALYST_INTRO`); a line whose speaker cannot be identified is kept, because the statement splitter also misses real management turns. A deck bullet that runs on without punctuation is split at the bullet marker only; chart numbers are not targets; one call can hold several rows of the same metric+period only on different dates (the chain orders them and the date key collapses the rest); the year of a Q4 call's unlabelled "for the year" is a rule, not a fact, so a Q4 call that talks about the year just ended yields the next year.
- **Tests.** `reality_engine/tests/test_pilot3_guidance.py` (43 tests: number ranges and pairs, period rules, fixture metric/period/unit/quote, past measurements and macro forecasts dropped, **reported actuals and tariff rates filtered**, the metric-is-the-subject rules and a share of a total, the revision chain, quote-on-page, `queries.guidance_rows` with `as_of`, the twelve real-database targets on a `.tmp` copy, **plus the T-056 cases: next/coming year forward, the backward-looking quarter, the nearest explicit label, a guided-range actual, `other`'s clause rule, a segment number, a comparison base, the running header, one row per metric+period+value+date with the restatement linked, the project spend beside its total, the seven review leftovers, and the restated estimate that must stay**, **plus the T-058 cases: the worded magnitude with NULL low/high, the 70s bucket, the flattish direction, "will get to" as a cue, the three sentences that must stay out (a guided-range actual, a past exceptional item, a board appointment), CAGR as revenue growth with the EBITDA-CAGR counter-case, the store-day KPI as `other`, and the insurer's margin staying a margin under a profile**, **plus the T-062 cases: the growth sentence against a question's margin metric, the customer-mix list, the slice of a stated total, the "in the Q2 level" quarter and the "next quarter", the reduction/accretion as a change, the IRP/APE top line and a worded direction read from its own words**, **plus the T-105 cases: the 60-62 million new loans, 18-20 MM customers and 25-40 bps opex-to-NTI targets with their `guidance_cue_v2` rule, the AUM 26-27 FY27 target and the medium-term 20-25 corridor read from the growth word and the previous statement, the five past/hypothetical sentences that must stay out, and a three-document fixture for the current-target view (`superseded_rows`, `as_of` before and after the last filing, `history=true`)**, **plus the T-166 cases (round 4 adds the per-clause agency check, the real guidance table, the past-figure set and the slide-title speaker; round 3's `_table_block` is gone): the real Chola ICRA/CRISIL/HFC industry sentences rejected while the management 20-25% corridor stays, the previous-sentence attribution with its company-actor counter-case, the real BEL analyst question rejected by the moderator-intro speaker set while a named MD on a "Management"-only call still yields a row, and the real BEL 25-31% band and 120-crore order-intake row rejected while the INR30,000 crore target and the 23-25% corridor stay**). `reality_engine/tests/test_pilot3_speakers.py` (8 tests: the participants block and its document-label guard, the moderator's "with us today" names, bare name lines with the analysts excluded, a Q&A answer after an analyst becoming management, an unplaceable speaker counted but not stored, **a page-numbered footer becoming boilerplate and leaving the quote, and a media call with no moderator opening `qa` at its first journalist**). `plugins/reality-data/tests/test_lookups_pilot3.py` (24 tests, all passing) adds the tool, the revision chain, the search period normalisation (`FY26` echoes `FY26`, never `FYFY26`), the undated-document search and the statements fallback.

### O7. pilot3 embedding retrieval test (T-049, 4 Nov 2026)

**Paid runs, 4 Nov 2026 (Owner approved $1):** 1B done, 4,606 text pages + 1,451 deck images, **$0.1224** actual (images about 1,000 tokens each, not the ~270 the DeepInfra page suggests); 8B started with `--max-usd 0.45`. Gold file `D:\RealityEngine\pilot3\embed_test\gold.json` (112 questions: 68 commentary, 44 factual; gold = corpus pages holding the exact quote of a right or partly right 4 Nov re-answer, so it leans towards pages bm25 already finds). Eval: `python -m reality_engine.pilot3.embed_test eval --gold D:\RealityEngine\pilot3\embed_test\gold.json --model 1b,8b` (`--out` is the cache folder, not a file).

The pilot answers text questions through `pilot3_search` (bm25). Before any embedding spend, one question has to be measured, not assumed: **does a dense page vector put the page that answers a question above the page bm25 puts there?** `reality_engine/pilot3/embed_test.py` measures it on the pilot3 corpus with the two approved DeepInfra models. It makes **no paid call by itself**: `plan` is offline, `--dry-run` uses a fake client, and the paid run is one command the controller starts with Owner's $1 approval.

```bash
python -m reality_engine.pilot3.embed_test plan                                    # counts, tokens, cost; no network
python -m reality_engine.pilot3.embed_test embed --model 1b --max-usd 0.25          # text vectors, resumable, budget-capped
python -m reality_engine.pilot3.embed_test embed --model 1b --images --max-usd 0.25 # plus deck page images
python -m reality_engine.pilot3.embed_test embed --model 8b --max-usd 0.50
python -m reality_engine.pilot3.embed_test embed --model 1b --dry-run --out .tmp\embed_dry   # fake client, offline
python -m reality_engine.pilot3.embed_test eval --gold tasks\...\gold.json --model 1b,8b      # writes EVAL.xlsx
python -m pytest reality_engine/tests/test_pilot3_embed_test.py -q                           # 15 tests
```

- **Corpus** (`plan` on the 3 Nov database, 4 Nov 2026): `doc_page` rows joined to `doc` on `doc_key` where `doc_type` is transcript / deck / results / press release / annual report and `doc.known_at >= '2025-04-01'` -- **100 documents, 4,606 pages**: annual_report 8 / 2,349, deck 32 / 1,456, transcript 25 / 420, results 13 / 303, press_release 22 / 78. The text item is one header line (`KEC | deck | <title> | filed <date> | page N`) plus the page text cut at **30,000 characters**; the header is included in the token estimate. 14,651,744 characters = **3,662,936 text tokens at chars/4**. Text is read read-only through `connect_ro`; nothing is written to the database.
- **Deck images.** Every deck page is also a ~**110 DPI JPEG** of its source PDF (PyMuPDF first -- 1.28.2 on the MSI -- else pypdfium2; `plan` prints which). The PDF path is `doc.source_key`, which is pages.db's `source_path` that `build.py` carries into `doc`; a missing absolute path falls back to `REALITY_RAW_ROOT/<doc_key>` (the old `history/...` keys). On the 3 Nov database **100/100 corpus PDFs and 32/32 deck PDFs were found**, so the render path has no gap; a page that still cannot be found or rendered is skipped with a counted reason (`no_pdf`, `render_error`) and never stops the run.
- **API.** DeepInfra OpenAI-compatible `https://api.deepinfra.com/v1/openai/embeddings`, key from `DEEPINFRA_API_KEY` (never printed; absent key stops before any request). Request `{"model", "input", "input_type": "document"|"query", "encoding_format": "float"}` (DeepInfra rejects `task` for Nemotron 3.5 with HTTP 400 "use input_type"; fixed at merge, 4 Nov; the code keeps `task` names internally and maps `search_query` to `query`); an image item is the content-part list `[{"type":"text","text":<header>},{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,..."}}]`. Models `nvidia/Nemotron-3.5-Embed-1B-BF16` and `nvidia/Nemotron-3.5-Embed-8B-BF16` at their default dimensions (the length the response carries is printed and stored). Prices per million tokens: 1B $0.015 text / $0.035 image, 8B $0.035 / $0.070. `usage.prompt_tokens` is read from every reply and added to the spend; 16 items per request, 4 requests in flight, 429/5xx retried with 1/2/4/8 s backoff.
- **Cost, 4,606 pages** (plan; the image figure assumes 1,700 tokens/page, which the embed run probes on the first 5 images and prints before continuing): **1B $0.0549 text + $0.0866 image = $0.1416**; **8B $0.1282 + $0.1733 = $0.3015**. Both models, text and images, fit the approved **$1**. The full-corpus dry run spent a fake $0.0549, the same as the plan's 1B text estimate, so the estimate is calibrated.
- **Retries (9 Nov 2026).** HTTP 429/5xx, network errors and a read timeout mid-response (`TimeoutError`, which is not a `URLError`; the 9 Nov p20 run died on one at page 1,984) are retried with backoff, 5 attempts.
- **Budget and resume.** `embed` stops before a request whose projected cost would cross `--max-usd` (the projection is the larger of chars/4 for the batch and the running mean tokens per item), so the spend can never run past the cap by more than one request. Vectors are cached in `D:\RealityEngine\pilot3\embed_test\<model>_text.npy` / `<model>_image.npy` plus `<model>_<kind>.index.json` (`doc_key`, `page`, `kind`; `--out` or `PILOT3_EMBED_DIR` moves the folder). A run skips pages already cached, so a stopped run resumes; a truncated index is cut to the shorter side and a corrupt pair is re-embedded, both with a printed note.
- **Eval.** Gold file = JSON list of `{qid, symbol, question, as_of, gold: [[doc_key, page], ...], date_from?, date_to?, doc_type?}`. A question's pool is that symbol's corpus pages with `known_at <= as_of` (and inside `date_from`/`date_to` on the filing date and the document type when given). Methods: **bm25 alone** (the same FTS5 query the `pilot3_search` tool builds -- up to 12 quoted words OR-joined -- ordered by bm25 over the pool), **dense alone** per model (cosine; the question embedded with `task="search_query"`, the page with `task="document"`), **hybrid** = reciprocal-rank fusion of bm25 and dense (k=60), and **deck text+image max** (a deck page scores the better of its text and image vectors). The report prints hit@1 / hit@5 / hit@10 / hit@50 and MRR per method and the gold rank of every question under every method (``-`` = the method never returned a gold page; a page no method returns is not credited to a later position), writes `D:\RealityEngine\pilot3\embed_test\EVAL.xlsx` (summary + one row per question) and prints the same summary table. Dense coverage per question is printed as `coverage_<model>` so an eval over a partly embedded corpus cannot be read as a fair comparison. The query vectors are the only paid tokens in `eval` (35 tokens for the 3-question dry-run fixture).
- **Drift from the brief.** The brief said to reuse `lookups_pilot3` search scoring; that module lives in `plugins/reality-data/server/lookups_pilot3.py` and importing it pulls the MCP server's `core` module and plugin path. `embed_test.py` therefore rebuilds the same query (12 quoted words, OR) and applies the same pool predicates over the pilot3 database directly; `tests` pin the bm25 order on a fixture. Since 4 Nov 2026 the pilot3 store is also a catalogued reality-data database (`db='pilot3'`, section O8), so a `sql(db='pilot3')` call can read it too; the eval keeps `connect_ro` because it reads `doc_key`/`page` over the whole corpus rather than through the tool's row limit.
- **State, 4 Nov 2026.** `plan` prints the table above and `32/32 deck PDFs found`; a full offline `embed --dry-run --model 1b` embedded all 4,606 pages for a fake $0.0549, and `eval --dry-run` on a 3-question gold fixture (one deck page per company) produced: bm25 hit@1 33% / hit@5 67% / hit@50 100% / MRR 0.461, 1B dense 0% (random vectors, as expected), 1B hybrid hit@50 100% / MRR 0.055. **No paid call has been made.** Next: Opus runs `embed --model 1b --images --max-usd 0.25`, `embed --model 8b --images --max-usd 0.50`, then `eval --gold <the 300-question gold file>` and reads EVAL.xlsx; the question the run answers is whether dense/hybrid beat bm25 on hit@5 and MRR.
- **Paid result, 4 Nov 2026.** 112 gold questions (`D:\RealityEngine\pilot3\embed_test\gold.json`, 68 commentary / 44 factual). Hit@10 / MRR: bm25 35% / 0.18, 1B dense 38% / 0.19, 1B hybrid 46% / 0.22, 8B dense 45% / 0.20, 8B hybrid 52% / 0.23; hit@50 8B dense 82%. `deck_max` equals dense because image cosines run ~0.07 below text cosines, so max() always takes text (method flaw); a deck-only check (`image_test.json`, 52 questions) gives 8B text top-5 42%, image 29%, z-score blend 35%: images add nothing. Spend 1B $0.1224, 8B $0.2683. Report `D:\RealityEngine\reports\2026-11-04_embedding_test.html`.
- **Tests.** `reality_engine/tests/test_pilot3_embed_test.py` (15 tests, all pass in this sandbox): plan counts and cost lines on a fixture database, header/truncation, the image content-part format and a real JPEG render (skipped when no renderer), batching (no request over 16 items, 4 in flight), the budget stop before a batch, a zero budget embedding nothing, resume from the cache making no request, the image probe skipping a page with no PDF, RRF and the hit/MRR metrics on a 3-question fixture, the pool's as_of/date/type filters, bm25 returning the gold page first, `embed --dry-run` + `eval` end to end through the CLI (writing `EVAL.xlsx`), the paid client refusing without a key, and a truncated cache index. The tests build under `.tmp/`, because pytest's own temp root is denied in the DSH sandbox.

### O8. reality-data tool gaps, the BAJ lender ratio and the KEC order gap (T-049, 4 Nov 2026)

The 4 Nov re-answer grade (`D:\RealityEngine\reports\2026-11-04_mcp_reanswer_grade.html`) found five tool gaps and one data gap. No model call and no network fetch was made: every fix is a rule, a default or a catalog entry.

- **`pilot3` is a catalogued database.** It was the one store the catalog never listed, so `schema(table, db='pilot3')` answered "not found" and a model could not discover the tables it was being routed to. `core.DB_FILES` / `DB_ALIASES` (`pilot3`, `pilot`, `p3`; the path is the routed store since T-203 -- the pinned `REALITY_PILOT3_DB`, else the registered store that holds the call's symbol -- so the fixture tests read the same file the tools do) and `catalog.DB_SPECS` / `DB_DESCRIPTIONS` now carry it, with per-table auto descriptions and `DATE_COLUMNS` (`doc_page_fts` is hidden: it mirrors `doc_page.text`). The shipped `catalog_cache.json` predates the store, so `catalog._fill_missing` introspects any `DB_SPECS` key the cache lacks on first use (~4 s for pilot3) instead of forcing a full `--refresh`; `catalog_view(db='pilot3')`, `get_schema(table, db='pilot3')` and `sql(db='pilot3')` all resolve through it.
- **`pilot3_sql` text cut.** Every text cell was trimmed to 400 characters with no way to widen it, so an answer about wording could not read the paragraph it needed. `pilot3_sql(query, limit=100, max_chars=400)`: default unchanged, hard cap 8,000, the reply echoes `max_chars`, the tool description and the server instructions say to pass `max_chars=8000` for long page text.
- **HINDALCO diluted EPS FY26 — the basis default.** `pilot3_fin("HINDALCO","eps_diluted","FY26")` returned the standalone 45.31 where 60.20 was wanted: the store held both bases and the standalone row came first. The store was right (consolidated 60.20 / 60.31, standalone 45.31 / 45.40). With no `basis` asked, a mixed reply is filtered to its consolidated rows and the reply carries `basis_assumed='consolidated'`; `basis='standalone'` is the explicit ask. Every row labels its basis (`not_stated` when the store has none).
- **BAJFINANCE FY26 opex / net total income — the annual row.** Only per-quarter rows existed; `ratio_panel` had no `opex_to_net_total_income_pct` at all. `reality_engine/pilot3/ratios.py` adds formula `F_OPEX_NTI` = `100 * (employee_cost + fee_commission_expense + other_expenses + depreciation) / (total_income - finance_cost)` and `_lender_opex()`, which derives one row per fiscal year and basis from the XBRL annual lines (all six inputs required, `known_at` = the max of the inputs, `input_refs` = the six `fa:` rows). FY26 consolidated **33.34%** (opex 17,776.29 cr over NTI 53,323.55 cr), FY25 33.20%, standalone FY26 34.36% / FY25 34.08%. NTI equals the reported net total income (53,324 cr) and the cost components reconcile with the reported pre-impairment operating profit (53,324 - 17,776 = 35,548 cr).
- **KEC order announcements, April-July 2025 — classification, not a fetch gap.** `bse_announcements.ann` holds 18 KEC order filings in FY26 (the first five, 1 Apr - 25 Jun 2025, filed under `Company Update / Press Release / Media Release`, the rest under `Award of Order / Receipt of Order`) and all 18 bodies are held in `pilot60_history/KEC/material_filing`; `raw\material_announcement\KEC` holds two other files and the coverage workbook's `fetch_worklist` does not list them. The five were *in* pilot3 as `press_release` titled "Press Release / Media Release", so `pilot3_docs(doc_type='announcement')` and any order question saw 13 of 18. `docs_collect.py` now types an announcement whose headline announces new orders (`ORDER_HEADLINE`: "new order(s) ... secured") as `announcement` whatever its sub-category, and `_ann_title` titles a filing under the generic sub-category by its headline ("...new orders of Rs. 1,236 crores secured..."). No PDF is missing, so no fetch command is needed: a re-run of `python -m reality_engine.pilot3.docs_collect --out D:\RealityEngine\pilot3\pages.db` and `build --part registry` (or `--part all`) retypes the five on the live database.
- **HINDALCO Q3 FY26 tariff cost — the $34M/$54M rows.** The statement rows are exact and correct: Q3 FY26 (18 Feb 2026 call, 11 Feb 2026 deck) says "$54 million from Oswego fires and $34 million from tariffs"; Q2 FY26 had a $54 million *tariff* impact — two different items sharing 54, which is where a reader crosses them. The wrong *stored rows* were in `guidance`: a tariff rate stored as an FY26 EBITDA margin (50%, from "232 aluminium tariffs at 50%"), "Adjusted EBITDA down 9% YoY" stored as revenue growth, and Q3 FY26 cost actuals labelled FY26 / Q3FY25. `guidance.PAST_ONLY` now rejects `down N% YoY`, `impacted by` and `came in at`; `RATE_OF` rejects a percentage that is the rate of a tariff/duty. On a copy rebuilt with `--part guidance`: HINDALCO 131 -> 117 rows, all 8 wrong tariff rows gone, KEC 381 and BAJFINANCE 148 unchanged, and the twelve ticket targets still extracted.
- **State and commands (4 Nov 2026).** The ratios rebuild on a copy printed the acceptance row:
  ```bash
  Copy-Item "$env:REALITY_DATA_ROOT\pilot3\pilot3.db" .tmp/pilot3_copy.db
  python -m reality_engine.pilot3.build --out .tmp/pilot3_copy.db --part ratios
  # FY26 consolidated 33.3367 pct F_OPEX_NTI, inputs fa:BAJFINANCE:FY26:consolidated:{employee_cost,
  # fee_commission_expense, other_expenses, depreciation, total_income, finance_cost}#<rowid>
  python -m pytest plugins/reality-data/tests reality_engine/tests -q -k "pilot3 or lookups"
  ```
  Tests: `plugins/reality-data/tests/test_reality_data.py` (8 databases in the catalog, `schema('kpi_series', db='pilot3')`), `plugins/reality-data/tests/test_lookups_pilot3.py` (24 tests: `max_chars` default/cap/`bad_max_chars`, the consolidated default with the basis label, the current-target view with `history=true`; the MCP stdio test skips only in a sandbox that blocks child-process pipes), `reality_engine/tests/test_pilot3_ratios.py` (new, 2 tests: the FY26 row with its inputs; no row when an input is missing), `reality_engine/tests/test_pilot3_docs.py` (an order press release becomes an announcement titled by its headline), `reality_engine/tests/test_pilot3_guidance.py` (43 tests incl. the wrong-row assertion, T-105's Q2 FY27 cases, the current-target fixture, T-166's outside-forecast/speaker/noise cases, round 4's clause/table/past-figure/speaker cases and T-187's four restored targets, gross-margin filter and three rightly-removed classes; the count was 9 when this sandbox run was made). In this DSH sandbox pytest's own `tmp_path` cannot run at all (pytest's `mkdir(mode=0o700)` temp root is unlistable here): the selection gave 105 passed / 22 errors from fixture setup (`test_pilot3_docs` 3, `test_pilot3_kpi` 6, `test_pilot3_ocr` 13) before `test_pilot3_ocr` and `test_pilot3_profile` stopped using it (a local `.tmp` fixture, as `test_pilot3_second_read.py` does); the 3 docs tests were run through a driver with an ordinary directory and pass, and on the controller they run as written. The live `pilot3.db` still needs `docs_collect` + `build --part registry` (order typing) and `build --part guidance` (guidance rows) plus an MCP restart before sessions see them.
  Tests: `plugins/reality-data/tests/test_reality_data.py` (8 databases in the catalog, `schema('kpi_series', db='pilot3')`), `plugins/reality-data/tests/test_lookups_pilot3.py` (24 tests at this run: `max_chars` default/cap/`bad_max_chars`, the consolidated default with the basis label, the current-target view with `history=true`; 43 passed on 11 Nov 2026 after T-186 added the `FactTests` group; the MCP stdio test skips only in a sandbox that blocks child-process pipes), `reality_engine/tests/test_pilot3_ratios.py` (new, 2 tests: the FY26 row with its inputs; no row when an input is missing), `reality_engine/tests/test_pilot3_docs.py` (an order press release becomes an announcement titled by its headline), `reality_engine/tests/test_pilot3_guidance.py` (40 tests incl. the wrong-row assertion, T-105's Q2 FY27 cases, the current-target fixture, T-166's outside-forecast/speaker/noise cases and round 4's clause/table/past-figure/speaker cases; the count was 9 when this sandbox run was made). In this DSH sandbox pytest's own `tmp_path` cannot run at all (pytest's `mkdir(mode=0o700)` temp root is unlistable here): the selection gave 105 passed / 22 errors from fixture setup (`test_pilot3_docs` 3, `test_pilot3_kpi` 6, `test_pilot3_ocr` 13) before `test_pilot3_ocr` and `test_pilot3_profile` stopped using it (a local `.tmp` fixture, as `test_pilot3_second_read.py` does); the 3 docs tests were run through a driver with an ordinary directory and pass, and on the controller they run as written. The live `pilot3.db` still needs `docs_collect` + `build --part registry` (order typing) and `build --part guidance` (guidance rows) plus an MCP restart before sessions see them.

### O9. Fast checks for a pilot3 extractor fix (T-049, 4 Nov 2026)

A full rebuild is eight minutes and the whole-database integration tests build it, so a fix round checks one
company and a fixed set of pages instead.

```bash
python -m pytest reality_engine/tests -q -k pilot3 -m "not slow"                          # fix round: 51 s in this sandbox (the tmp_path fixture errors are the sandbox's, see below)
python -m pytest reality_engine/tests -q                                                  # at merge, slow tests included
python -m reality_engine.pilot3.build --out .tmp/pilot3_kec.db --part kpi --symbols KEC   # one company: 125 s
python -m reality_engine.pilot3.checkpages run                                            # fixed pages: found / missing, 5.5 s
python -m reality_engine.pilot3.checkpages make                                           # regenerate the fixture and its baseline
python -m reality_engine.pilot3.regression_set score --all                                # hand-read gate: 0 FAIL required (T-122)
```

- **One company (`build.py --symbols`).** Only the extractors are limited (`extract`, `kpi`, `transcripts`,
  `guidance`); they already delete and rewrite one company's rows. `registry`, `pages`, `stores` and `ratios`
  rebuild every company's rows and ignore `--symbols` (`--help` says so). Measured 4 Nov 2026 on a copy of the
  live database (23,558 pages): full `--part kpi` **502.7 s**, `--part kpi --symbols KEC` **125.1 s**, and the
  KEC rows are identical -- 6,876 rows, the same 6,824 `(metric, fiscal_period, value, doc_key, page)` keys with
  no row on either side only.
- **Fixed check pages (`reality_engine/pilot3/checkpages.py`).** `make` writes
  `reality_engine/tests/fixtures/pilot3_checkpages.json` from the 4 Nov graded answers
  (`D:\RealityEngine\pilot3\answer_run2`, new grade R or P only): every non-zero answer number whose quote maps
  to one to three `doc_page` rows (the quote's first 120 normalised characters occur in the page) on a document
  type an extractor reads -- 314 page numbers. `run` re-extracts only those pages (plus each document's first
  three, so its reporting period is read as in a full build) with the current `kpi` and `guidance` code, from the
  stored page text and, for the table and chart rules, the PDF word boxes of that same page. It works on a
  throwaway copy under `.tmp/`; the live database is only opened read-only. It prints found / missing per company
  with the missing list and takes about 6 s.
- **Baseline, 4 Nov 2026** (recorded in the fixture): **145 / 314 found** -- KEC 29/78, BAJFINANCE 59/113,
  HINDALCO 57/123. A missing number is not automatically a defect: many answers come from the tables and
  narrative of the other sessions (annual-report prose, segment charts), so the count is a floor a change must
  not drop below. The 4 Nov review round holds it at 145 (KEC 29, BAJFINANCE 59, HINDALCO 57).
  `reality_engine/tests/test_pilot3_checkpages.py` runs `run` and asserts every company is at or
  above it (skipped where the live database, the fixture or the raw PDFs are absent).
- **Markers.** `reality_engine/tests/conftest.py` registers `slow`; the two `test_pilot3_core.py` integration
  tests (module fixture `built` -> `build.build(db, "all")`, about 8 min) carry `@pytest.mark.slow`.
  `test_pilot3_checkpages.py` is unmarked: three fast tests (quote mapping, value/unit match, `run` end to end on
  a synthetic page) and the baseline test. In this DSH sandbox the selection gives 115 passed and 20 errors from
  fixture setup only (the `tmp_path` root is denied, as in O8); the controller runs it as written.

### O10. pilot3 profiles: any company list (T-056, 4 Nov 2026)

`reality_engine/pilot3/profile.py` (new) turns the three-company pilot3 build into a build for any company list from one JSON file: `name`, `pages_db`, `raw_root` (with its `manifest.csv`), `out`, `window_start`, optional `price_start` (default `2019-01-01`, T-155) and `companies` (`symbol`, `name`, `bse_code`, `isins`, `sector`, `lender`). The committed profile is `tasks/night_loop/pilot10_profile.json`; `--profile <json>` is taken by `docs_collect`, `build`, `kpi`, `transcripts` and `guidance`, and without it every command behaves exactly as before (the three pilot3 companies into `pilot3.db`, `--symbols` limiting only the extractors).

- **Company literals live in the JSON.** `profile.load` returns a `Profile` / `ProfileCompany`; `profile.company(symbol)` returns the `gap_loop` `Company` the store readers take (db_name and questions empty), `profile.is_lender(symbol)` answers from the profile's `lender` flag (without a profile, the filed interest/premium lines of the default database through `lender.filed_lender`; T-094 removed the old `ratios.LENDERS` list), and `registry`, `stores`, `statements`, `ratios`, `kpi`, `transcripts`, `guidance`, `call_dates` and `docs_collect` read the active profile through these helpers.
- **docs_collect under a profile** reads the raw `manifest.csv` only (`status='ok'` rows; `known_at = dissem_ts`, bucket -> `doc_type`), writes the same `doc` / `doc_page` / FTS tables and makes no store lookup and no directory walk; a bucket with no document (`concall_audio_link`, `skip`), a file not on disk and a row without a dissemination time are counted, not written. `collect_manifest()` is the entry point.
- **No sandbox.** `kpi.extract_company` and `transcripts._transcript_docs` take `sandbox=None` under a profile and read `pages_db` only; the sandbox root is never joined.
- **Window.** `stores.apply_window` deletes rows dated before `window_start` from `fin_quarter_xbrl.period_end`, `fin_annual_line.period_end` (plus `bulk_block_deal.deal_date` and `insider_trade.intimation_date`); **T-155 (9 Nov 2026)** `price_delivery.date`, `index_price.date` and `valuation_daily.date` keep their rows from `price_start` instead (profile key, default `2019-01-01`; `profile.load` refuses an earlier date), so a five-year price or P/E range is answerable on a build whose documents start at `window_start`. `stores.trim_derived` cuts `valuation_daily` at `price_start` (a day whose PE/PB/EV inputs are not known keeps close and market cap with NULL ratios) and `ratio_panel` still at `window_start`. With a profile `compute_start` earlier than `window_start` the rows of `fin_quarter_xbrl`, `fin_annual_line` and `price_delivery` from it up to the window move to `<table>_input` (inputs only; `ratios.build_ratios` reads them through TEMP views); the `price_delivery` copy stops at `price_start`, so main and input never list the same day. The shareholding tables are the exception (T-088): `shp_category.quarter_end`, `shp_holder.quarter_end` and `shp_pledge.quarter_end` keep every quarter from `compute_start` (`stores.HISTORY_TABLES`), since the percentage base and the pledge history are answers, not inputs. No profile, no filter.
- **`--symbols` limits every part** under a profile (`profile.set_scope`), so a profile database built for one company holds one company; without a profile it still limits only the extractors. `--out` and `--pages-db` override the profile's paths.
- **MCP.** `lookups_pilot3.pilot_symbols()` takes the allowed companies from the chosen store's `company` table (T-090: always, for the default database too; `PILOT3_SYMBOLS` is only the fallback when an older build has no such table), so `pilot3_kpi` and the rest serve a profile build with no code change. T-203 routes each call to the registered store that holds the symbol (`REALITY_PILOT3_STORES`); `REALITY_PILOT3_DB` still pins one store. An HP worker gets the variable from `hp_worker start --pilot-db <path>` (T-070): the file is staged and copied to `C:\RE\data\<basename>` exactly like a `--dbs` file and named in that job's `reality-data` MCP `env`; a missing path is refused, and without the flag the patch is byte-for-byte unchanged.
- **Measured 4 Nov 2026.** Without a profile: `checkpages run` 145 found (29/78, 59/113, 57/123) and `build --part kpi --symbols KEC` on a copy plus the four `--ocr-db` databases reproduces 6,915 KEC `kpi_series` rows exactly (96 s). With the pilot10 profile, MARUTI: `docs_collect` 147 documents / 1,170 pages (17 s); `build` registry 0.2 s, pages 0.5 s, stores 15.5 s, kpi 11.8 s, transcripts 0.3 s, guidance 0.4 s -> `company` 1 row, `doc` 147 all dated, `fin_quarter_xbrl` 164 rows (min `period_end` 2025-12-31), `fin_annual_line` 260, `price_delivery` 516 (min 2025-10-01; T-155 now keeps prices from `price_start`, so a default build holds them from 2019-01-01), `shp_category` 180, `kpi_series` 161; `transcript_statement` and `guidance` 0 because MARUTI's five `concall_transcript` filings are one-page cover letters. The full picture is blueprint section 9.
- **Loop 2 stores and ratios (T-056, 4 Nov 2026; blueprint section 9a).** `stores.py`: `BANK_TAGS` / `LIFE_TAGS` read by taxonomy marker in `_quarter_extras` (a bank's `InterestExpended`, an insurer's `GrossPremiumIncome`), `build_share_fallback` (shareholding-pattern total for every quarter end, written beside the paid-up row; T-073), `build_deals`, `build_insiders`, `build_index_prices` (by ISIN; `schema.py` tables `bulk_block_deal`, `insider_trade`, `index_price`), `apply_window` / `trim_derived` (`INPUT_TABLES`). `statements.py` (profile builds only): bank / insurer annual P&L through `SECTOR_TAGS`, `Capital` + `ReservesAndSurplus` or `ShareholdersFunds` as net worth, lender `cash_and_equivalents` from the cash-flow closing cash, derived `investments` and annual `ebitda`. `ratios.py`: `_input_views`, `_split_factor` (annual EPS restated across a bonus or split), `F_COST_INCOME`, `POINT_IN_TIME` quarter-labelled copies of H1 ratios, one `dividend_per_share` per fiscal year, valuation on the basis that has both a share count and a quarterly statement (T-073), zero dividend yield only with a filed zero cash payout. `profile.py`: optional `compute_start`, `extra_indices`, `price_start` (T-155). MCP: `server.py` and `catalog.py` list the three tables for `pilot3_sql`. Timings on the 10-company copy: stores 140 s, ratios 1.4 s; `--part ratios` is idempotent (identical rows). Tests: `test_pilot3_ratios.py` (7), `test_pilot3_core.py` (bank / life mapping, share fallback, deals and insiders by ISIN, index relative return, annual-line gating), `test_pilot3_profile.py` (`compute_start`, `extra_indices`, `price_start`), `test_pilot3_price_window.py` (T-155).
- **Test:** `reality_engine/tests/test_pilot3_profile.py` (8 tests: committed profile, no-profile defaults, manifest -> pages -> registry/pages/kpi/transcripts/guidance with a nonexistent sandbox root, window filter, `--symbols` scoping, lookups on a `REALITY_PILOT3_DB` database, `compute_start`/`extra_indices`, `price_start` default and refusal). Its fixture PDF wraps its text (`insert_textbox`): a clipped line states no figure, so the KPI part would write no row.
- **Price history from 2019 (T-155, 9 Nov 2026).** `profile.price_start()` returns the profile's `price_start` (default `2019-01-01`; `load` raises `ValueError` on an earlier date). `stores.build_prices` reads the raw `px_nse_adj` / `px_bse_adj` rows from it, `apply_window` keeps `price_delivery` / `index_price` / `valuation_daily` from it, `build_index_prices` computes its lookback returns from it, and `ratios._valuation` starts its day loop there (the only ratios change is that day floor: every input is still filtered by `known_at <= day`). `test_pilot3_price_window.py` pins a 2020 price/index/valuation row on a profile whose `window_start` is 2023-10-01, the `ValueError`, the later `price_start`, and the disjoint `price_delivery_input` copy.
- **Generated profile and no hand lists (T-094, 6 Nov 2026; blueprint sections 7, 7a, 9).** `reality_engine/pilot3/make_profile.py` writes a profile from symbols or ISINs (`python -m reality_engine.pilot3.make_profile <SYM|ISIN>... --name <n> --root <dir> [--raw-root <dir>] --window-start <day> --compute-start <day> --out <json> [--check-db <built.db>] [--isin <ISIN>] [--bse-code <code>]`): name, BSE code and every ISIN from the stores (`symbol_isin_history`, `isin_rekey_log`, `corporate_documents`, `shp_index`, `results_xbrl.filings`, `master_companies`, same-issuer checked), `sector` from `company_industry` joined by ISIN through `reality_engine/pilot3/sector_map.yaml` (kept out of `lexicon/`; 191 basic industries: 139 family, 52 honest `unknown` (T-133 remap 9 Nov 2026; T-214 remapped four on 15 Nov 2026); 1,669 of the 2,041 labelled ISINs in a family, 372 honest unknown), and `lender` from the taxonomy's own list (bank, NBFC, housing finance, microfinance, life and general insurance) independent of the family. The label is tried by every ISIN then the symbol (14 rescued, 2 families); `master_companies.industry` is a second tier only when the taxonomy has nothing (usable for 495 of 5,358, clean map 135, adds 64 companies), and the BSE industry on `board_meetings` a third (`bse_industry` in the yaml, only a single value for the issuer; 46 clean names, adds 99 companies). Across the 5,358 active companies: 1,784 (33.3%) in a family (1,612 current ISIN, 9 history ISIN, 64 master, 99 BSE), 3,574 (66.7%) unknown, 3,210 (59.9%) with no taxonomy row at all (mostly BSE-only; the rest stay `unknown` and are reported, T-214 15 Nov 2026). `reality_engine/pilot3/lender.py` is the one filed-line test (`fin_quarter_xbrl` interest/premium lines): `lookups_pilot3._is_lender`, `make_profile --check-db` and the no-profile `profile.is_lender` all call it; the profile itself cannot, because it is written before the database it builds (0 disagreements on `pilot10.db`). `master_companies.sector` is unused. No company list lives in code: without a profile `profile.symbols()` reads the default database's `company` table, and `docs_collect`/`profile` no longer import `gap_loop.company.COMPANIES`; the KEC site-manifest case is a general manifest lookup (a top-level folder named `<symbol>` or `<symbol>_*`); `PILOT3_SYMBOLS`, `kpi.COMPANIES`, `DEFAULT_SYMBOLS` and `ratios.LENDERS` are gone (`test_pilot3_no_company_literals.py` `OFFENDERS` empty, 7 passed; checkpages 146; `test_pilot3_preferred.py` 11 passed). Part 3 (five unseen: DALBHARAT, POWERGRID, TATAELXSI, APOLLOHOSP, DLF) built rc 0 in 270 s `docs_collect` + 814.8 s build (comparatives 405.6, extract 258.3, stores 113.8 s), 151.2 MB build + 218.7 MB pages = 74.0 MB/company; `scale_report --fixed stores=6` projects 311.8 h on one process, 52.0 h on 6 and 501 GB for 6,940. Stores fixed cost measured on 1/2/5 companies: 16.4/27.9/59.9 s -> ~5.9 s fixed + ~10.8 s per company (the earlier 2-vs-10 gap was cold-cache I/O). Full evidence: `.tmp/T-094_report.md`.
  - **Companies not in `master_companies` (T-241, 24 Nov 2026).** `--isin` / `--bse-code` (one company only) pass the universe row's ids as a fallback (`company_row(..., fallback={"isin", "bse_code"})`). Order: master by the key (unchanged; a master company's JSON is byte-identical with or without the fallback, checked on 1STCUS and TATACONSUM) -> master by the fallback ISIN or BSE code -> a synthesized entry (`synthesized_row`): symbol = key, ISIN = the fallback ISIN (or `security_master`'s ISIN for the BSE code), ISINs via `issuer_isins`, sector and lender by the same taxonomy path (`label_of` -> `family_of` -> `bse_family`; never guessed from the symbol, so an unlabelled company stays `unknown`), name from `filed_name` (`security_master.name` by ISIN then BSE code, `results_xbrl.filings.company`, `shp_index.name`, else the symbol), marked `"master": false`. No fallback and no master row still raises `KeyError`. `tg_measure_build.build_company` appends `--isin` / `--bse-code` from the universe row on every build. Why: 300 of 4,652 `universe_fy27.csv` symbols miss master by symbol, 277 of them entirely (BSE-only, SME, new listings), and their builds died at `make_profile` (e.g. 4THGEN -> now `{"symbol": "4THGEN", "name": "FOURTH GENERATION INFORMATION", "bse_code": "532403", "isins": ["INE739B01039"], "sector": "unknown", "lender": false, "master": false}`). Tests: `reality_engine/tests/test_make_profile_fallback.py`.
- **Loop 3 printed comparatives (T-057, 4 Nov 2026; fix round 5 Nov 2026; blueprint section 9b).** `reality_engine/pilot3/comparatives.py` (`--part comparatives`, after `stores`, before `ratios`, in `all` only under a profile) reads each `results` PDF's **word boxes** (rotated by the page's `rotation_matrix` first) into `fin_quarter_printed`: every P&L column a quarterly table prints (current, preceding, year-ago, ytd, prior ytd, last full year), a canonical `line_item` from `reality_engine/pilot3/lexicon/results_lines.yaml`, rupees, `known_at` = `doc.known_at`, and `check_status` (`xbrl_ok` against `fin_quarter_xbrl`, `sum_ok` from the table's own identities, `repeat_ok` when a DIFFERENT filing printed the same period and value, `unchecked` = stored but never used by ratios). A page must be a P&L table: segment, ratio/margin, non-IFRS reconciliation, `Less:` and bracketed-cost pages are refused. EPS is checked with 2 units of its own printed decimals, never the table's scale. `ratios.py` then takes a quarter the XBRL window does not hold from the earliest filing that printed it, adds QoQ (`F_REV_QOQ`, `F_PAT_QOQ`), YoY from the same filing's year-ago column only when that cell is `xbrl_ok`, `repeat_ok` or `sum_ok` (better check first) and belongs to the year-ago quarter (T-088), TTM from one filing's printed columns decided by the table's shape (`last_fy + ytd - prior_ytd` when it prints a ytd; a Q4 table prints the year; `F_TTM_PRINTED`) when fewer than four quarters are held, and printed full years (`F_FY_PRINTED`). `pilot3_fin` falls back to the table after `fin_quarter_xbrl` (`definition` `printed_comparative`), and `pilot3_sql`/`catalog` list it.
  - **Trap.** `schema.create` DROPS every table it names, so a per-symbol rebuild must not use it: the part calls `schema.ensure` (`CREATE TABLE IF NOT EXISTS` + indexes) and then `DELETE FROM fin_quarter_printed WHERE symbol=?` (HANDOFF 4 Nov: one company's rebuild erased the other nine).
  - **Fast check.** `python -m reality_engine.pilot3.build --profile tasks/night_loop/pilot10_profile.json --part comparatives --symbols HDFCBANK,MARUTI,KEC --out D:\RealityEngine\pilot10\scratch\w_cmp.db` takes 30-40 s; all ten take about 4 min. `--part ratios --out <copy>` (about 5 s) rebuilds every company from the merged quarters. Measured on the pilot10 copy 5 Nov 2026 (pre-T-073 baseline): 6,685 rows (fix round; 5,587 before), A1 651 -> 682 of 898, `valuation_daily.pe` days BAJFINANCE 188 (244 before the fix), ETERNAL 130 (72), HINDALCO 245, HINDUNILVR 178, INFY 8, KEC 188 (117), MARUTI 130 (6), SBILIFE 6, SUNPHARMA 246, HDFCBANK 11; `pytest reality_engine/tests/test_pilot3_comparatives.py -q` 18 passed.
  - **T-073 store defects (5 Nov 2026; blueprint 9c).** Four general rules, no company named. (1) `build_share_fallback` writes the `shp_category` `shareholding_pattern` total (`source_table='shp_category'`) for every quarter end and basis beside the paid-up row; `ratios._share_count` / `_valuation` prefer it by its own `known_at`, `pilot3_holding` orders it first. (2) `stores.STOCK_COST_TAGS` reads `PurchasesOfStockInTrade` and the finished-goods inventory change from `results_xbrl.facts` (the `quarterly` view lacks them), the same captions are in `lexicon/results_lines.yaml`, and `ratios._gross_margin` (`F_GROSS_M`) = (revenue - materials - purchases - inventory change) / revenue for non-lenders. (3) The printed role pool follows the quarter end and the column count (Q1 "year ended" is `last_fy`, Q4 is `ytd`/`prior_ytd`, a 5/6-column Q2/Q3 carries `last_fy`), `_assign_tokens` matches monotonically so a missing middle cell cannot slide the columns, `_valuation` requires both a share count and a quarterly statement on its basis, and a missing last full year comes from `fin_annual_line` (`last_fy(annual)+ytd-prior_ytd`, stated in `input_refs.ttm`). (4) A YTD flow in a document filed after the quarter ended, with no period in its own sentence, is `fiscal_period='YTD'` with `as_of_date` = filing day; a segment named after a share of the total ("~70% from T&D") keeps the row `total` (`kpi.py`). (5) The pilot10 profile sets `compute_start='2024-07-01'` and lists KEC's earlier ISIN `INE389H01014` and SUNPHARMA's `INE044A01028`: the four quarters before the window are read through `<table>_input` and the ratios TEMP views, so `valuation_daily` has PE/EV on all 269 sessions for every company with a share count from 1 Oct 2025 (was 11-255 PE, 0-245 EV; both counts predate T-155, which keeps valuation days from `price_start`, NULL PE/PB/EV before the first known quarter) and INFY's 2025-11-14 PE is 22.14 on trailing EPS 67.87; the document answer tables still start at the window (0 earlier document rows, 0 `known_at > date`, 0 ratio rows before their period end). EV/EBITDA uses the latest filed annual **or half-year** balance sheet and `input_refs.net_debt` names it (HINDALCO rests on FY26: no derived H1 net debt); lenders keep none. SBILIFE keeps 230 valuation sessions (first exact share count known 2025-11-28) and PE from 2026-01-28. Measured: A1 759/898 (round 1 732), no company below, checkpages 145; `test_pilot3_comparatives.py` 21, `test_pilot3_ratios.py` 12, `test_pilot3_profile.py` 6 of 7 (one pre-existing failure, see blueprint 9c).

- **T-208 unseen stores: KEI, MEDANTA, PVRINOX (14 Nov 2026).** Three measurement stores built from the s10 raw
  (T-168) with the Blue Star recipe and **no code change**: `D:/RealityEngine/s10/{kei,medanta,pvrinox}/<name>.db`
  (profile JSON, `pages.db` and `raw/manifest.csv` beside each). The per-company manifest is the shared
  `D:\RealityEngine\raw\pilot60_history\manifest.csv` filtered to the company's ISIN (only `status='ok'` rows are read;
  the PDFs were already on disk under `raw\pilot60_history\<SYM>`: KEI 307, MEDANTA 438, PVRINOX 321 ok files).
  Commands, one company at a time: `python -m reality_engine.pilot3.make_profile <SYM> --name <n> --root
  D:\RealityEngine\s10\<n> --window-start 2024-04-01 --compute-start 2019-01-01 --out <n>_profile.json`, then
  `docs_collect --profile <json>` (also writes `pages.db`), then `build --profile <json> --out <n>.db --part <part>`
  for `registry pages transcripts kpi guidance stores comparatives preferred ratios segments notes checks events`
  (logs `b_<part>.log`). Result, all 13 parts rc=0: KEI 284 docs / 3,526 pages (168 needs_ocr), MEDANTA 425 / 3,653
  (56), PVRINOX 315 / 3,777 (180); `fin_quarter_xbrl` 472/404/405, `fin_quarter_printed` 2,184/1,971/1,248,
  `kpi_series` 391/666/475, `guidance` 36/23/15, `transcript_statement` 1,128/4,330/3,276, `shp_category` 44/34/46,
  `price_delivery` 3,892/1,976/3,892. Side-by-side with `bluestar.db`: `D:/RealityEngine/s10/coverage_after.csv`;
  per-family per-quarter input: `<sym>/coverage_before.csv`; the pages with no or a jumbled text layer are listed in
  `<sym>/ocr_needed.csv` (KEI 169 = 168 no-text + 1 jumbled, MEDANTA 56, PVRINOX 184 = 180 + 4); round 2 OCR'd
  them on the HP (bullet below).
  **Skipped (not run):** embedding (paid DeepInfra, needs
  Owner's OK), `ocr` (RapidOCR; T-208 round 2 used the HP TextRecognizer on those pages instead), and the model-based
  `atoms`/`page_reader` step (not in the Blue Star part order; `atoms` follows `checks` only in the code's `all`
  order). **Known gap:** the s10 fetch held announcements, not the SHP XBRL family, so `shp_holder` and `shp_pledge`
  are empty in all three (the `shp_index` promoter/public rows still land in `shp_category`). Sector keys: KEI
  `consumer_durables` (taxonomy "Cables - Electricals"), MEDANTA `healthcare_hospitals`, PVRINOX `retail` (the closest
  family; the taxonomy maps "Film Production Distribution & Exhibition" to `unknown`). Stores are written to the new
  registry `D:/RealityEngine/s10/stores_s10.json` (`python -m reality_engine.scripts.store_registry --scan
  D:/RealityEngine/s10 --no-default --out D:/RealityEngine/s10/stores_s10.json`); the live `stores.json` is unchanged
  for Claude to review. Accept passed: all three `<sym>.db` exist.
  **Eagle review (14 Nov):** period labels are right in the stores (Q4 rows present; `coverage_before.csv` labels
  are filing quarters). Defect: PVRINOX Q2 FY27 results (`quarterly_results/fa10203c...pdf`) carry a garbled embedded
  text layer ("Revpnul' from ooerulions") that the jumbled-layer check passed as ok, so revenue_from_operations is
  missing for Q2 FY27 in both bases and consolidated `exceptional_items` holds the PBT figure (3,511). The HP OCR of
  every `ocr_needed.csv` page plus every results/press-release/deck page under a label-dictionary hit rate ran in
  round 2 (next bullet); the defect is NOT gone and needs a code change (three causes listed there). Registry stays
  separate until then.
- **T-208 round 2: OCR the bad pages on the HP, then rebuild (14 Nov 2026).** No code change; scripts under `.tmp/`
  (`score_pages.py`, `make_seed.py`, `merge_ocr.py`, `backup_dbs.py`, `coverage.py`, `prove_fix.py`).
  1. **Garbled layers the round-1 check missed.** Rule fixed before the first run: a page token is CLEAN when it is a
     word of the build's label lexicon (`reality_engine/pilot3/lexicon/*.yaml` + `business_abbrev.txt`) or of the repo's
     own English prose (`docs/`, `tasks/`), or a clean number; score = clean / scored tokens (single characters and
     bare separators not scored); pages under 30 tokens are `too_short`. **Threshold 0.75**; scope results /
     press_release / deck. Result: 2,436 pages scored (KEI 866, MEDANTA 814, PVRINOX 756), **95 under 0.75 that round
     1 passed as ok**: KEI 26 (deck 20, results 6), MEDANTA 32 (deck 24, results 8), PVRINOX 37 (deck 31,
     press_release 2, results 4). PVRINOX `fa10203c` p3 scores 0.5852 (474 of 810 clean) and is on the list.
     Artifacts: `<sym>/ocr_score_pages.csv` (all pages) and `<sym>/ocr_plan_round2.csv` (round-1 list + these).
     One page above the threshold was added by hand, disclosed: `fa10203c` p9 (0.7827, the consolidated P&L; the
     ticket names that figure and its labels are garbled).
  2. **OCR on the HP** (console unlocked flags=1; one company at a time; hidden S4U task, nothing on screen): the seed
     `.tmp/ocr_<SYM>.db` is an `ocr_page` database holding the pages the score added, so `plan --input-db <seed>
     --pages-db <pages.db>` lists exactly those plus `ocr.pending()` (the needs_ocr pages):
     `python -m reality_engine.pilot3.hp_ocr plan --symbols <SYM> --input-db .tmp/ocr_<SYM>.db --pages-db
     D:/RealityEngine/s10/<n>/pages.db --plan-out D:/RealityEngine/s10/<n>/ocr/hp_plan.jsonl --stage
     D:/RealityEngine/s10/<n>/ocr/hp_stage`, then `run --timeout 900`, `fetch --plan-out ... --gz
     .../ocr/ocr_pages.jsonl.gz --out .../ocr/ocr_textrec.db`, `cleanup` (keeps the installed package, removes the
     tasks and copied PDFs: `package=True root=False task=False`). 504 page reads in 4 runs (409 round-1 + 95
     score-found; KEI 194, MEDANTA 88, PVRINOX 217 + 5), 319 s (95 pages/min), **5 error rows = 1.0%** (MEDANTA 1,
     PVRINOX 4 `NullReferenceException`), 500 unique pages in the three `ocr/ocr_textrec.db`.
  3. **Merge into each `pages.db`**, pre-registered rule: a page OCR'd text replaces the layer when the page is
     `needs_ocr`, or when its OCR dictionary score is at least the old score + 0.10; the old method label is kept for
     audit; an OCR error or empty text keeps the page. Result **411 pages take OCR text** (KEI 168, MEDANTA 62,
     PVRINOX 181): 399 `needs_ocr` -> method `ocr_textrec`, and **12 results pages** keep `script_text` with the OCR
     text (MEDANTA 7, PVRINOX 5) because the OCR is a clear improvement. 84 OCR'd pages kept their layer (75 deck,
     7 results, 2 press_release: OCR did not beat it by 0.10; their OCR rows stay in the db), plus the 5 error pages.
     `<sym>/ocr_merge_log.csv` lists all 500 OCR'd pages with the current method, both dictionary scores and the
     decision (`already_ocr` 411, `keep` 84, `keep_ocr_error` 5); a second merge run is a no-op.
  4. **Backups and rebuild.** Each store backed up as `<sym>_before_ocr_2026-11-14.db` (sqlite backup API), then the
     13 parts again (`build --profile <json> --out <sym>.db --part <part>`, logs `b2_<part>.log`): **39 runs rc=0**,
     8.4 min total (KEI 193 s, MEDANTA 146 s, PVRINOX 166 s). Store `doc_page.needs_ocr` 168/56/180 -> **0/1/4**;
     `doc_page` method `ocr_textrec` 0 -> 168/55/176; FTS reindexed. **Every answer table's row count is unchanged**
     (`fin_quarter_printed` 2,184/1,971/1,248; `kpi_series` 391/666/475; `transcript_statement` 1,128/4,330/3,276;
     `guidance` 36/23/15): the KPI/transcript extractors now read the OCR pages (`needs_ocr` 0 in their logs) but find
     no row they did not already have there, and the printed reader does not read them at all. Before/after per
     company and table: **`D:/RealityEngine/s10/coverage_after_ocr.csv`** (132 rows).
  5. **The PVRINOX defect is NOT gone, and the OCR path alone cannot remove it** (stop-and-describe rule; no
     `reality_engine/` change made). In the rebuilt store `fin_quarter_current` has no `revenue_from_operations` for
     Q2FY27 in either basis and consolidated `exceptional_items` is still 3,511 mn (p9); `pilot3_fin` returns
     `found=false`. Three independent causes: (a) `comparatives` reads `page.get_text("words")` from the PDF, never
     `doc_page` or `ocr_page` -- 12 results pages changed in `pages.db` and `fin_quarter_printed` is row-for-row the
     same (2,184/1,971/1,248 rows, all three stores; PVRINOX Q2FY27: 18 printed rows, no revenue), so
     `--ocr-db`/`page_atom` cannot help; (b) the `exceptional_items` row is a **wrapped printed label**: p9 prints
     "Profit before share in net profit /(loss) of joint venture," then "3 exceptional items and tax (1-2) 3,511 ...",
     and the continuation line matches `exceptional_items` alone -- this reproduces in the PDF layer AND the OCR words,
     so the garbled layer was never its cause; (c) the TextRecognizer truncates p3's label to "Revenue fro" (the page
     prints "Revenue from operations", 20,620 read correctly; total income 20,907 = 20,620 + other income 287) and
     reads p9's current-quarter revenue as "1,051" (the printed value is 21,051: 6-month 37,273 = 21,051 + 16,222,
     and total income 21,393 = 21,051 + other income 342), so feeding OCR words as-is would store a 20x-wrong
     consolidated revenue. `v2/page_words.words_for` also calls p3/p9 `ok` (its share heuristics), so the T-189 route
     returns the garbled PDF words for them. Needed: (1) `comparatives._extract_symbol` to take its words from
     `v2.page_words.words_for(store, doc_key, page, ocr_dbs)` and use the OCR words when the dictionary score is under
     the threshold, with `build.py` passing its `ocr_inputs` to `comparatives.run`; (2) join a wrapped label line to
     the row it belongs to before `match_line` (a general rule, any company); (3) make `page_words.quality` use the
     dictionary score, not only its share heuristics; (4) the durable Q2FY27 fix is the NSE XBRL filing --
     `results_xbrl.db` holds 566 filings for 2026-09-30 but only 2026-03-31 and 2026-06-30 for INE191H01014, so a fetch
     is missing, not a parse. `.tmp/prove_fix.py` prints both word sources through `comparatives.read_page` as the
     evidence for (b) and (c). Round 3 implements (1)-(3); the XBRL fetch (4) is still missing but no longer needed
     for the printed revenue.
- **T-208 round 3: the printed reader takes OCR words for garbled pages and joins wrapped labels (14 Nov 2026).** **Live rebuild (Wolf, 14 Nov 05:00):** after the merge each s10 store was backed up as `<n>_before_r3_2026-11-14.db`, then `build --part comparatives|preferred|ratios --ocr-db <n>/ocr/ocr_textrec.db`, then `stores|preferred|ratios` again to take the Q2FY27 XBRL that T-212 fetched (all rc=0). PVRINOX Q2FY27 `fin_quarter_current`: revenue 20,620 mn SA / 21,051 mn consolidated, PAT 2,532 / 2,631; `fin_quarter_xbrl` Q2FY27 22 SA + 23 consolidated rows in each of the three stores. `bluestar.db` rebuilt 06:25 the same way (backup `bluestar_before_r3_2026-11-14.db`, `--ocr-db ocr/ocr_bluestar.db`, comparatives/stores/preferred/ratios rc=0): Q2FY27 consolidated `exceptional_items` now 23.02 cr (was 133.61, the PBT line), revenue 2,930.95 cr unchanged.
  Code: `reality_engine/v2/page_words.py` (`dictionary`, `dictionary_score`, `quality`), `reality_engine/pilot3/comparatives.py`
  (`match_line`, `_fuzzy_score`, `_prefix_score`, `_continues`, `_data_labels`, `read_page`, `_table_rows`, `run`,
  `_extract_symbol`), `reality_engine/pilot3/build.py` (passes `store_db=out` and `ocr_inputs(out, ocr_dbs)`),
  test `reality_engine/tests/test_comparatives_wrapped_ocr.py` (6 tests).
  1. **Dictionary-score rule (`page_words.quality`).** A page token is CLEAN when it is a clean number, a word of the
     build's label lexicon (`pilot3/lexicon/*.yaml` + `business_abbrev.txt`) or a word of `pilot3/en_vocab.txt`; score
     = clean / scored tokens; single characters and bare separators are not scored; fewer than 30 scored tokens is
     `too_short` and not judged. **Threshold 0.75** (same as round 2). Measured on word boxes: PVRINOX `fa10203c` p3
     0.47 and p9 0.60 (both `jumbled`; round 2's page-text score with the docs/tasks prose corpus gave 0.59/0.78 --
     `en_vocab.txt` stands in for that corpus so a build needs no checkout). Below the threshold `words_for` returns
     the `ocr_page` words.
  2. **`comparatives` reads those words.** `run(..., store_db=<db>, ocr_dbs=<ocr dbs>)`; for each results page
     `_extract_symbol` asks `page_words.words_for`; when the text layer scores under the threshold and OCR exists, the
     text layer's own table leads and the OCR table only FILLS items it lost (an OCR cell never replaces a printed
     cell); a page with no text layer is read from OCR alone. Every OCR-read cell is gated: it is stored only when the
     page's own arithmetic or the XBRL confirms it (`ocr_unreconciled` in the review CSV otherwise), and a gated
     `revenue_from_operations` is dropped before the existing total-income-minus-other-income derivation runs. No
     coverage-row bookkeeping is touched, so a right printed row cannot be lost to an OCR guess.
  3. **Wrapped labels.** `_data_labels` joins a label line that prints no number to the next numbered row when the
     next label starts mid-phrase (a lower-case first word or `and`/`or`/`of` after a line ending mid-sentence);
     `match_line` then matches the joined label with `anchor=2`, so a phrase that lives only in the continuation
     ("... exceptional items and tax") cannot name the row. All printed labels are matched with `anchor=2`: a phrase
     buried mid-label is not the row (`Profit/(Loss) after exceptional item and tax from discontinued operations` is
     not `exceptional_items`). A two-token pattern may not skip an alphabetic word longer than three characters
     (`Other comprehensive income` is not `other income`), while OCR split noise (`tol 11 expenses`) still matches;
     an OCR-truncated label may match the START of a pattern (`Revenue fro` -> `revenue from operations`) and its
     figure is kept only when the arithmetic confirms it.
  4. **Tests.** `python -m pytest reality_engine/tests/test_comparatives_wrapped_ocr.py -q` -> 6 passed (wrapped
     label joins; p9's profit line is not `exceptional_items`; a page under the dictionary threshold takes its OCR
     words; an OCR figure that breaks the arithmetic is not stored, the derived one is; a truncated label is kept only
     when its figure reconciles). Existing `test_pilot3_comparatives.py` 21 passed, `test_v2_page_words.py` 5 passed.
  5. **Proof on copies** (`python -m reality_engine.scripts.store_diff`, `--parts comparatives,preferred,ratios`,
     `--base <main checkout> --head .`; the sandbox cannot create `git worktree` under the main repo's `.git`, so the
     main checkout path is passed instead of `main`; the store's `ocr_textrec.db`/`ocr_bluestar.db` is copied beside
     each copy as `<stem>_ocr.db` because the diff's rebuild passes no `--ocr-db`):
     - PVRINOX (`--target pvrinox`, `.tmp/store_diff_t208r3_12`): `fin_quarter_printed` 1,248 -> 1,270 (15 removed,
       37 added, 1.20 %), `ratio_panel` 541 -> 551 (1 changed), gates 0, **no longer served 0**. `fin_quarter_current`
       Q2FY27: standalone `revenue_from_operations` **20,620 mn (p3)**, consolidated **21,051 mn (p9)**, both
       `sum_ok`; `exceptional_items` **3,511 gone** (and 4,267). The consolidated figure is derived from the page's
       own arithmetic (21,393 - 342); the OCR's `1,051` was rejected by `total_income = revenue + other_income` and by
       `current + preceding = ytd`, and the standalone 20,620 is the printed row behind the truncated label.
     - KEI (`.tmp/store_diff_t208r3_13`): 2,184 -> 2,172 (21 removed, 9 added, 0.96 %), gates 0, no longer served 0.
       Removed: 3 mixed-unit `total_income` note rows and 5 tiny `tax`/`other_income` note rows that were unchecked
       duplicates; 5 `tax` rows CHANGED to the correct XBRL-confirmed values (e.g. Q1FY27 current 5.59 -> 950.24 mn)
       and the `11 Other Comprehensive Income/(Loss)` row no longer lands as `other_income`.
     - MEDANTA (`.tmp/store_diff_t208r3_14`): 1,971 -> 2,082 (30 removed, 141 added, 1.52 %), gates 0, no longer
       served 0; 108 new keys, all OCR-filled `sum_ok` rows from a page that printed (e.g. page 15: pbt/pat/tax/
       total comprehensive income for H1FY23 and FY23). The "removed" rows are whole-row hash changes on the same key
       (added twin rows), not lost keys; 3 unchecked `exceptional_items` rows taken from a "Profit before ... exceptional
       items and tax" line are gone (same defect as 3,511).
     - BLUESTAR (`.tmp/store_diff_t208r3_15`): 1,850 -> 1,839 (28 removed, 17 added, 1.51 %), gates 0, no longer
       served 0. `exceptional_items` now comes from the real "Exceptional items (refer note 4)" row (Q2FY27 current
       133.61 -> 23.02, H1FY27 259.23 -> 32.19, Q1FY27 preceding 125.62 -> 9.17) instead of the "Profit before share
       of profit of joint ventures, exceptional items and tax" line; two `pbt_before_exceptional` rows are added from
       that line; mixed-unit note rows (page 7/12) are gone.
     The four stores' only remaining unchecked losses are mixed-unit note rows and the removed `exceptional_items`
     lines above; every store reports 0 rows the serving tools would no longer return. The `ratios` part changes only
     PVRINOX's `pat_before_exceptional_ttm` (2.99 -> 6.50 bn, the bogus 3,511 no longer subtracted).
  6. **Open.** The NSE XBRL filing for PVRINOX 2026-09-30 is still missing (`results_xbrl.db`), so the current
     revenue is `fin_quarter_printed`, not XBRL. Untested on the remaining stores: the dictionary threshold may flag
     other jumbled pages and the OCR fill will then add rows (all gated); run the same store_diff before merging.

## 5. Code tools: outline and typecheck (T-054, 4 Nov 2026)

Retired 4 Nov 2026 (moved to the Recycle Bin, history in `tasks/archive/code-intel_install/`): the `plugins/code-intel` plugin — its AST index and CLI, and the stdio server's core, LSP client and server modules — and its test module.

`plugins/code-tools/` replaces the retired code-intel LSP. A resident `basedpyright-langserver` cost ~800 MB per worker and code-intel answered 1.5% of tool calls (423 of 28,787 over 207 runs); the two tools here run and exit, so nothing stays resident between calls.

- `outline(file)` — `plugins/code-tools/tools.py` walks one file with Python `ast` and returns every class, function and method with `name`, `kind`, `line`, `end_line`, the parent class and the first docstring line.
- `typecheck(files)` — one `basedpyright --outputjson` run with the checkout's `pyrightconfig.json` (120 s cap, the tree killed on timeout), returning `{errors: [{file, line, message}], error_count, seconds}`.

The MCP server is `plugins/code-tools/server.py` (`mcp__code-tools__outline`, `mcp__code-tools__typecheck`; `CODE_TOOLS_ROOT` sets the checkout); `plugins/code-tools/ct.py` is the CLI form the briefs name as the fallback. Wiring: `reality_engine/scripts/run_deepseek_harness.py` (`code_tools_patch` re-roots it at a worktree worker's checkout), `reality_engine/scripts/hp_worker.py` (`mcp_patch`), `.mcp.json`, `pyrightconfig.json`, `reality_engine/scripts/build_worker_context.py` (the pack's section 1) and `plugins/dsh-worker/server/core.py` (`TOOL_INSTRUCTION`); `plugins/dsh-worker/server/progress.py` counts `mcp__code-tools__*` as read-only. `plugins/dsh-worker/server/context_pack.py` now requires the `Evidence:` brief field (seven fields, `Evidence:` after `Accept:`), and `plugins/dsh-worker/server/plugin_server.py` states the seven in the `start_worker` description. The dsh profiles take the row in `tasks/dsh_profiles/code-tools.insert.yml`, replacing the old `mcp-code-intel` block. Tests: `plugins/code-tools/tests/test_code_tools.py`.

## 6. Loop checks: the night loop's frozen evals (T-055, 4 Nov 2026)

`reality_engine/night_eval/` (standard library + sqlite3, no model or network call) turns `tasks/night_loop/GOAL.md` into commands. `qset.py check <dir>` runs the line schema and Phase 1's Q1 sector fit (every `sector_fit` metric and row-need metric in that sector's list of `tasks/night_loop/questions/sector_vocab.json`, i.e. its own ids plus `universal` and `technical`), Q2 coverage (per company: each lens >= 10, orders 1st >= 40 %, 2nd >= 25 %, 3rd >= 10 %, needed document types) and Q3 (order-1 questions need >= 3 variations; two questions of the same symbol above 0.8 normalised token Jaccard are near-duplicates). `qset.py split <dir>` is the fixed split `int(sha256(qid)[:8],16) % 10 < 7` = dev, writing `dev.jsonl` beside the set and hidden to `.tmp/night_eval/hidden.jsonl` (the wrapper moves it; a hidden question is never printed). `answerable.py` scores A1 per need -- a typed-table row (symbol, period, basis, metric, `known_at <= as_of`; a need marked `new_table` names a Phase 2 table and is met only once the db holds it with a row for the symbol) or the `pilot3_search` bm25 page search called in-process (`plugins/reality-data/server/lookups_pilot3.py`, never through the MCP server) -- and lists the dev unmet needs by `table.metric` / `doc:<type>` as the next loop's work list; `--hidden` prints counts only. `guards.py` measures A3 provenance (value in quote, quote's first 80 normalised characters on the cited `doc_page`, `page_missing` counted separately) on the rows a branch added, A4 counts (XBRL disagreement of deck/release/transcript revenue-PAT-EBITDA at the total dimension, kpi periods starting after the document date, `known_at` before the filing, duplicate `doc.sha256`, rows per page above p99, margins > 100 %), A5 (the changed `build.py` parts on a COPY under `.tmp` with a `sitecustomize` that makes every socket connect raise, plus added lines under `reality_engine/pilot3/` scanned for company literals, ISINs, BSE codes, raw-data paths and hashes, plus the protected paths), A6 (the wrapper's test result, `--a6 ok`) and A7 (pages read and build seconds from `--timing`). `decide.py` prints ACCEPT only when A1-dev rises, A1-hidden and every company hold, A3 >= 98 %, A4 counts do not rise, A5 passes and A6 is green, with A7 allowed to rise <= 20 % only with an A1-dev gain of a point. `run_loop.py` launches one hidden `claude -p` session through `reality_engine/scripts/session_runner.py` (Opus, effort medium, <= 150 turns, 2 h, `--disallowedTools` Agent, the worker merge/push tools and `git push`/`git merge`) and prints exit, turns, tokens, `limited`; `audit.py` scans transcripts for reads of `hidden.jsonl` or `D:\RealityEngine\pilot3\answer_run*`. Commands and thresholds: `reality_engine/night_eval/README.md`. Tests: `reality_engine/tests/test_night_eval.py` (fixture sqlite databases, six-question sector sets and a temporary git repository under `.tmp`; `tmp_path` is denied in the dsh sandbox).

Known baseline on the 4 Nov live db (sample, `guards --limit 40`): A3 67 % with 40 cited pages absent from `doc_page` -- the annual-report rows (`fin_annual_line`, `doc_key` like `49222`) cite AR pages the pages part has not stored, so A3 on those rows cannot pass until the ARs are paged. A4 on the same db: 0 duplicate `doc.sha256`, 0 margins > 100 %, 0 periods starting after the document date, 2065 XBRL disagreements (the store carries several conflicting KPI rows per company/period) -- all comparable numbers for "not up".

### O11. pilot3 segments from the raw results XBRL (loop 2, 4 Nov 2026)
Script: `reality_engine/pilot3/xbrl_segments.py`; run it with `python -m reality_engine.pilot3.build --profile <json> --part segments --out <db>`
(`run(db_path, symbols)` returns files, rows, single-segment rows and check failures per symbol). The XBRL files are read through `raw_store` (one `prefetch` per company): since T-102 they live on Drive, and a run that skipped missing local files silently wrote 0 segment rows (8 Nov rebuild lost 1,334 kpi rows until this fix). Why: the results
store keeps only undimensioned totals, so per-segment values were lost at parse time. How:
1. File list from `results_xbrl.db.filings` by the company's ISINs and `period_end >= window_start`; a revision of the
   same period and basis keeps the latest `dissem_ts|broadcast_ts`. Raw files from `raw_market/nse_results_xbrl`.
2. Each context is read for axis, member and period (ids vary by filing). Concepts: `SegmentRevenue`,
   `SegmentProfitLossBeforeTaxAndFinanceCosts`, `SegmentAssets`, `SegmentLiabilities`; life insurers sum net premium,
   `IncomeFormInvestments`, `OtherIncome`, `TransferOfFundsFromShareholdersAccount` (`is_reported` 0) and use `SurplusDeficit`
   as EBIT. Only contexts ending on the filing's period end count. Quarter, H1/H2, 9M and FY contexts all become rows.
3. `Single segment` filings (flag read from the file) write `dimension='single_segment'`, not a filler.
4. Names: leading `(a)` dropped, punctuation collapsed, mapped per company (`_canonical`): names that occur together in one filing never merge; similar names (ratio >= 0.85) that never occur together merge to the spelling in the most filings (tie: latest filing); `raw_label` keeps the name as filed. A single-segment description of 'NA' or empty gives the label "Single segment".
5. `kpi.run` deletes only rows whose `source_type` is not `xbrl_segment`, so a later kpi rebuild keeps them.
6. Check 3 (`reconcile`): segment revenue less `InterSegmentRevenue` against `SegmentRevenueFromOperations`, 1%.
Result on the pilot10 copy: 10 companies, 0 check-3 failures, A1 571 -> 601. Tests: `reality_engine/tests/test_pilot3_xbrl_segments.py`.
Known limits: `kpi_series.value` for these rows is rupees as filed (`unit` inr, scale 1), unlike deck rows in crore.

### O12. Calculator tool and the answer number check (T-072, 5 Nov 2026)
31 of the 120 answer misses in the 600 hand-read answers were a worker's head sum or a ten-times unit slip while the data
was right (a market cap of Rs 32.20 lakh crore for 3.22; gross NPAs of Rs 3,574 crore for 35,736). Two pieces:
1. `pilot3_calc` (reality-data MCP, `plugins/reality-data/server/calc.py`): `+ - * / **`, parentheses and
   `sum/avg/min/max/round` over named inputs with units, walked from the AST (never `eval`). Inputs normalise once to a
   base unit (rupees, count, or a fraction for percent) and compute exactly with `Fraction`, so a unit mistake is an error
   message and never a number: subtracting shares from rupees or multiplying two rupee amounts fails. A money or count
   answer also prints rupees, crore, lakh crore and Indian digit grouping; a percent prints bps. One percentage minus another (T-109, 8 Nov) returns unit `percentage_points` with
   `percentage_points`, `bps` and `relative_change_pct` (27.09% -> 27.44% is +0.35 pp, +1.29% relative), so an answer never
   writes a pp move as a percent. `indian_grouping` is the
   12,34,567 form the answers need. Tests: `plugins/reality-data/tests/test_calc.py` (13).
2. `reality_engine/pilot3/number_check.py`:
   `python -m reality_engine.pilot3.number_check <answers.jsonl | answer.json | dir> [--tsv out.tsv] [--dev dev.tsv]`.
   Reason codes, each its own: `formula_mismatch` (a number's `formula`+`inputs`, or an older `computed: ...` source, does
   not recompute beyond its printed rounding; a source is read WHOLE or not at all -- `^` is an exponent, a root is
   evaluated, a fragment or an unparseable source is a warning, and a fraction is compared at both scales so
   `6,975/6,016-1` = 15.9% still fails 18.4% while `33,986/29,474` passes 115), `unit_slip` (a text amount matching a
   `numbers` entry only at 10x/100x/1000x, or a stated sum/ratio/percent that misses by such a factor; a two-significant-
   digit amount fires only when the answer prints that entry exactly nearby -- two printed digits are chance),
   `stated_working` ("A covers B 101.6 times", "X% of Y is Z", "from A to B, a fall of C", "N% below Y", "A + B = C";
   dates and years are never operands, a sum is read at both scales, a chain with `less`/`minus` is read whole or
   skipped, and a from-to percentage allows the endpoints' own printed rounding), `quote_mismatch` (only when the same
   digits carry a different value behind a different scale word; a value printed literally passes, a computed or ratio
   figure is not judged, and a value merely absent from a cut quote is a WARNING), `source_scale_mismatch` (T-129: a
   money entry's own `source` prints the entry's digits behind a different explicit scale word and the wrong amount --
   MARUTI-127's 4,136 crore sourced as "Rs 4,136 million"; the real amount, 413.6 crore, passes), `bad_grouping` (comma grouping
   neither Indian nor Western). `unmatched_amount` is a WARNING, not a block: prose quotes rounded intermediates an
   answer never lists, and blocking on those fails most honest answers. `--tsv` writes `file, qid, code, severity,
   detail, where`, one row per finding.
   `reality_engine/pilot3/answer_record.py` takes the same CLI as `record.py` (`<SYM> start <qid>`, `<SYM> answer <file>`,
   writing `.tmp/<SYM>_answers.jsonl`) and refuses a failing answer: failures printed, exit 1, a `check_failed` row
   appended; a retry carrying `"check_override": "<reason>"` records with `check_failures` and `check_override` attached.
3. Replay on 5 Nov (round 2) over the ten files of `D:\RealityEngine\pilot10\answer_a2`: 600 answers, 26 flagged, 37
   failing findings (unit_slip 24, formula_mismatch 10, stated_working 3); that run contains the 10 known misses. On the
   256-row dev set
   (`t072_dev.tsv`): 10 of 16 `arith_miss` caught (ETERNAL-057, ETERNAL-124 via sums, HDFCBANK-022/030/033/097,
   SUNPHARMA-116, INFY-019, KEC-119, BAJFINANCE-123, SBILIFE-117) and 3 of 240 graded-right answers flagged: two are real
   slips in the numbers list the grader missed (a gross-premium row ten times short of its own source; components ten times
   the answer text) and one is a false alarm (43.6 lakh crore of earning assets beside a 4,360-crore per-10bps row whose
   unit text quotes the same digits). Missed, and why: ETERNAL-082 (a market cap with no `numbers` entry and no stated
   formula), ETERNAL-124 (the sum has an unstated base), ETERNAL-126 (a 20%-of-volume scaling over a base in another
   sentence), HDFCBANK-063 (the percentage sits 57 characters before "from" and the same sentence holds a second range),
   KEC-109 (an H2 per-quarter division), KEC-110 (the bps claim's operand pair cannot be bound: 7-7.5% against 5.0% gives
   the 200-250 bps the text states). Tests: `reality_engine/tests/test_pilot3_number_check.py` (16).

### O13. Second reading an answer: its prose against its own numbers (T-083, 5 Nov 2026)
The re-run hand read put 89 of the 136 misses on a misread of the answer's own material. Three of those classes a
careful reader sees without the store: prose that contradicts its own figures (a growth series called "halving" when it
fell about a third; a margin series called "steady" while it falls), a cause with no figure, quote or named source, and an
answer that does not fit its question (four quarters asked and two given, a change dated before the window asked, a
standalone figure set against a consolidated one). `number_check.py` owns the arithmetic and is unchanged; this step
reads prose only and fixes nothing.
1. `reality_engine/pilot3/second_read.py`:
   `python -m reality_engine.pilot3.second_read --answers-dir <dir> --qids <file> --out <flags.jsonl>
   [--pass-no N] [--parallel N] [--limit N]`. It reads the `<SYM>_answers.jsonl` `event=answer` row for each qid (the
   last one when a qid has two) and `<SYM>_questions.json`, and sends the question, the prose and the answer's own
   `numbers` rows (value, unit, period, source, quote, `formula`/`inputs`; 40 rows, quotes cut at 200 characters) to
   `beam-free` (`reasoning_effort` low, 4000 output tokens, `x-opencode-session` from `go_session.session_id` on one
   stable job name per pass and the pool lane, `record_usage` to `spend.jsonl` in `tasks/ledgers/`, created on the first logged call and absent on laptop main until then). Resumable: a `qid` +
   `pass_no` already in `--out` is skipped, so pass 2 is the same command with `--pass-no 2`. One row per answer:
   `qid, pass_no, status, flags, dropped_flags, in_tok, out_tok, finish, attempts, error`.
2. Flags carry `kind` = `contradicts_own_numbers` | `unsourced_cause` | `question_misfit`, plus `claim` and `why`. A
   script check, not the model: `claim` must be a contiguous span of the answer prose after whitespace normalising
   (case-insensitive, wrapping quotation marks ignored); a flag that fails is dropped and counted in `dropped_flags`,
   never kept. A `question_misfit` about something missing may leave `claim` empty only when its `why` names a content
   word of the question. A truncated or unparseable reply is retried once and then recorded as `truncated` /
   `unparseable` / `api_error` / `rate_limited` -- never as "no flags"; HTTP 402 or a billing body stops the run
   (exit 3), and a missing key exits 2 before any call.
3. Dev run on `D:\RealityEngine\pilot10\answer_a3\t083_dev.tsv` (46 `read_miss`, 233 `right`, 25 `arith_miss` /
   `absent_miss` / `store_miss` that this step cannot see): pass 1 flagged 28 of the 46 `read_miss` answers, 19 of them
   for the graded fault (41%, target 50%), and 43 of the 233 `right` answers. Read flag by flag, those 43 hold 22 false
   alarms (9.4% of `right`, inside the 10% target) and 21 real slips the grade missed: a count ("six consecutive
   quarters"/"four targets") larger than the answer's own list, a quote attributed to the wrong call date, an operating
   margin labelled an EBITDA margin, a consolidated ratio set against a standalone one. Pass 2 agreed with pass 1 on the
   flagged / not-flagged verdict for 261 of 304 answers (85.9%); pass 1 cost 606,448 input and 207,505 output tokens
   (free model, ledger still records the tokens at $0). A single pass is a sample: the model is not deterministic.
   Three prompt rounds were run; round 3 is the best and is the prompt in the module. Kinds it cannot see: an item the
   store holds and the answer says it does not (a deck page, a macro series), a data fact the answer alone cannot show
   (a terminology error, an index move, a 200-day average before the price history starts), a cost the store exposes
   through period/basis labels the `numbers` rows did not keep, and a count of periods split across two answers.
   Tests: `reality_engine/tests/test_pilot3_second_read.py` (17, fake client, no network).
4. Hold-out, read by Opus (`answer_a3\t083_holdout_qids.txt`, 296 answers; flags in `answer_a3\second_read\`, the
   worker's dev files in its `worker_dev` folder): pass 1 flagged 22 of 43 `read` misses, 16 for the graded fault
   against a pass mark of 18, so the test failed; nothing calls this module in the answer path. The numbers in item 3
   are the worker's own reads. Same-sentence flags given for another reason count in the 16 (three of them). Pass 2
   adds one more answer. The 39 flagged right answers split into 18 false alarms, 11 clear slips and 10 unsupported
   causes; 21 of the 39 were read from the flag alone.

### O14. Financial-line answers: one preferred figure per period (T-088, 6 Nov 2026)
Store fixes 1 and 2 of the T-087 report. Six general rules, no company name in code; the measured results are in
`docs/PILOT3_BLUEPRINT.md` section 9d.
1. **Preferred comparative, `lookups_pilot3.fin`** (`_preferred`, `_printed_cell_ok`). A quarter's rows are grouped by
   (measure, period, basis) and ONE row returns: the newest filing known at `as_of`, `preferred: true`,
   `restated: true` when it differs from the first printing, and `alternatives` = the other distinct values with
   `filing_date`, `role` (current / preceding / year_ago / xbrl), `definition` and `check_status`. Tie on the filing
   date: XBRL > `xbrl_ok` > `repeat_ok` > `sum_ok` > a clean unchecked cell. A printed cell that failed its check can
   still be a genuine restatement (Bajaj Q2 FY26 19,992.38), so it is admitted when its `raw_token` is one printed
   number; a token carrying letters or a currency word is refused (`displayable_printed`, T-090). The `as_of` cut happens before the election, so a date before
   the restatement gets the older value. Annual rows pass through unchanged (their `definition` already separates
   reported / derived / company-stated).
2. **Same quarter for growth, `ratios._printed_year_ago`.** The base is the current filing's own `year_ago` cell
   for that line when its check is `xbrl_ok`, `repeat_ok` or `sum_ok` (`sum_ok` means the year-ago column added up,
   which is the comparative a growth uses: HINDUNILVR Q2 FY26 15,919 in the Q2 FY27 filing; its first printing
   16,241 is pre-restatement, T-088 round 2). Where one filing printed two cells for the line the better check wins
   (`xbrl_ok` > `repeat_ok` > `sum_ok`), so INFY's cash-flow "Total income" `sum_ok` cannot beat the XBRL-confirmed
   revenue cell. The cell's `fiscal_period` must equal the year-ago quarter. With no such cell the printed quarter
   store (`_quarters`) is used and the base ref is suffixed `@fallback` (38 rows on the copy); QoQ's preceding
   quarter is label-checked too, and a mismatch refuses the row rather than using another quarter (`_fiscal_q`).
   INFY Q2 FY27 consolidated 8.276 -> 10.6855%; HINDUNILVR Q2 FY27 14.4921 and Q1 FY27 10.0527 (restated bases).
3. **Stated and derived together, `lookups_pilot3.ratio`** (`_stated_ratios`). The `ratio_panel` rows carry
   `definition: derived` with formula and input refs; the company's own figure for the same ratio in `kpi_series`
   (the metric name or its `_pct` form) returns beside it as `definition: company_stated` with quote and page, for
   every period asked. Company rows only (`entity` = symbol), the consolidated basis first, then `conf_rank` and
   `known_at`; a subsidiary's figure is never the company's.
4. **Entity apart from basis, `kpi_series.entity`.** `kpi.py` adds the `entity` column (`SCHEMA`, `NEW_COLS`, `COLS`,
   `_row_entity`, `_row_basis`): the company's symbol or the subsidiary the row's dimension / page heading /
   paragraph names (`_entity_tokens` holds the lexicon's entity tokens and printed names, so a segment word like
   'commercial' is never an entity). `basis` only ever says consolidated / standalone / not_stated (the subsidiary
   token that used to live there moves to `entity`; a basis word stored in `dimension` becomes `basis`).
   `_entity_before` returning a reporting-basis token (the company's own name) is ignored. `page_basis` now also
   reads an entity heading printed in the page's footer ("Executive summary - Bajaj Housing Finance"). `kpi()`
   normalises an older build's `basis` token to `entity`, lists the company's rows first, labels `entity` and
   collapses exact duplicates (same metric, entity, dimension, period, value, unit).
5. **Trailing twelve months, `ratios._panel`.** `pat_ttm` (`F_PAT_TTM`) and `pat_before_exceptional_ttm`
   (`F_PAT_BE_TTM`) for every company with the last four quarters; the row's `input_refs` are the four `pat`
   quarters, and the before-exceptional row appends each quarter holding a non-zero `exceptional_items` **with its
   amount** (`fq:SYM:Q3FY26:consolidated:exceptional_items=-2652200000`). `ratio()` parses `input_refs` into
   `inputs` for these two metrics.
6. **The two INFY annual-line claims, `stores.build_annual`.** `_concatenated_value` drops an unverified
   (`value_check='not_found'`) fact whose value matches none of the two or more numbers its `value_raw` prints
   (917,626,822,725 from "9,176 (FY26); 8,227 (FY25)"). `_ar_page_bases` maps the ar_facts document to its pages.db
   page (sha256) and `_statement_basis` reads "the Company" / "the Group" wording, overriding a stored basis that
   says consolidated for both the standalone and the consolidated note (3,749 -> standalone, 9,176 -> consolidated).
8. **The election in the data, `reality_engine/pilot3/preferred.py` (T-090).** The preferred-comparative rule of
   item 1 has one home now: `order_key` / `elect` / `evidence_rank` / `displayable_printed` are the moves of
   `_preferred` / `_evidence_rank` / `_printed_cell_ok`, and `lookups_pilot3.fin` calls `elect`, so the tool and the
   stored columns cannot drift. `preferred_from` / `preferred_to` on `fin_quarter_xbrl` and `fin_quarter_printed`
   give the window, in whole YYYY-MM-DD days, in which a row is THE figure: preferred at day D when `preferred_from <= D` and
   (`preferred_to IS NULL` or `preferred_to > D`), one row per (symbol, line_item, fiscal_period, basis) at any D, and
   `fin_quarter_current` is the row preferred now. The new build part `preferred` writes it: it ALTERs the columns onto
   an older database, runs for `profile.symbols()` (`--symbols` limits it), and costs **0.1 s** for the ten pilot
   companies (7,330 windows, 5,408 keys). Re-run it after any part that rewrites those rows (`stores`,
   `comparatives`). The tie-break ends with `-rowid` (the first stored row) so moving the rule changed no answer:
   on the copy, 3,295 quarterly keys compared old vs new are **0 changed**, and `pilot3_fin` vs the columns is
   **0 differences**. Annual lines are not elected: 67 keys hold more than one row but one filing's values share
   its `known_at`, so the rule would pick by rowid (reported, not forced).
7. **Rebuild a copy, never the live file.** `stores` uses `schema.create`, which DROPS its tables: run
   `--part stores` for ALL companies (scope it with `--symbols` and the other companies' rows are deleted);
   `comparatives` and `kpi` rewrite one symbol at a time.
   ```
   # copy D:\RealityEngine\pilot10\pilot10.db -> .tmp\pilot10_w.db (sqlite3 backup, read-only source)
   python -m reality_engine.pilot3.build --profile tasks/night_loop/pilot10_profile.json --part stores --out .tmp\pilot10_w.db
   python -m reality_engine.pilot3.build --profile tasks/night_loop/pilot10_profile.json --part comparatives --symbols INFY,BAJFINANCE --out .tmp\pilot10_w.db
    python -m reality_engine.pilot3.build --profile tasks/night_loop/pilot10_profile.json --part preferred --out .tmp\pilot10_w.db
   python -m reality_engine.pilot3.build --profile tasks/night_loop/pilot10_profile.json --part ratios --out .tmp\pilot10_w.db
   python -m reality_engine.pilot3.build --profile tasks/night_loop/pilot10_profile.json --part kpi --symbols BAJFINANCE --out .tmp\pilot10_w.db
   set REALITY_PILOT3_DB=.tmp\pilot10_w.db      # the MCP lookups then read the copy
   python -m pytest reality_engine/tests/test_pilot3_preferred_data.py -q    # 6 passed
    python -m pytest reality_engine/tests/test_pilot3_preferred.py -q          # 11 passed
   python -m reality_engine.pilot3.checkpages run                             # 146 found (29/59/58), default pilot3.db
   ```
   `checkpages run --db .tmp/pilot10_w.db` finds 0/314 because the fixture's 81 `doc_key`s are the
   `pilot3.db` keys while pilot10 stores `SYMBOL/family/uuid.pdf` (the untouched live pilot10.db gives 0
   too). `preferred` must be re-run after any later part that rewrites the two quarter tables.
   The live `pilot10.db` still needs `stores` (all ten), `comparatives` (INFY, BAJFINANCE), `preferred`, `ratios` and `kpi`
   (BAJFINANCE) before a question sees the fix, plus an MCP restart. Measured on the copy: FIN preferred 19,992.38 cr
   with 20,180.76 as its alternative (as_of 2026-01-01: 20,180.76); INFY Q2 FY27 YoY 10.6855%; Bajaj ROE Q2 FY27
   stated 20.6 / derived 17.914, FY26 stated 18.1 / derived 16.958, Q1 FY27 stated 20.4; `kpi('BAJFINANCE','roe_pct',
   'FY26')` 12 values with the company's 9 first and `entity` on every row; the Q1 FY27 "cost of funds was 7.21%" row
   is `bhfl`; PAT TTM 22,066.48 cr on four inputs and 22,331.70 cr before exceptional with Q3 FY26 named; FY26
   `lease_liabilities` 9,176 consolidated / 3,749 standalone. Growth: **1 value changed** from live (INFY Q2 FY27
   consolidated 8.2762 -> 10.6855, base 44,490 `year_ago` `xbrl_ok` of the same filing); HINDUNILVR is back on its
   live values (Q2 FY27 14.4921 = 18,226 / 15,919 `year_ago` `sum_ok`; Q1 FY27 10.0527 = 17,341 / 15,757; Q3 FY26
   5.6891 and Q4 FY26 -0.5474 also same-filing `year_ago` cells), as are the MARUTI and SUNPHARMA rows the first
   round moved. 38 growth rows carry an `@fallback` base ref. Tests in this sandbox: `test_pilot3_preferred.py` 11,
   `test_pilot3_kpi.py` 96 + 6 tmp_path
   fixture errors (sandbox), `test_pilot3_ratios.py` 4 + 8 tmp_path errors run with `.tmp` as the writable root: 8
   passed, `test_pilot3_comparatives.py` 21, `test_pilot3_core.py` 27 + 2 tmp_path errors (driver: 2 passed),
   `test_pilot3_xbrl_segments.py` driver 5 passed, `test_pilot3_checkpages.py` 4.

### O23. Linked and missing call transcripts (T-157, 9 Nov 2026)

19 of the 70 not-right pilot20 answers failed only because the call text was not held: one-page transcript cover
letters (Adani Ports 13, IHCL 2, Havells 1) whose page text or link annotation names the real PDF, and calls with
no transcript document at all (Pidilite Q2 FY27). `reality_engine/pilot3/linked_transcripts.py` resolves both
(`--store <db> --raw-out <dir> [--symbols ...] [--apply]`, report-only without `--apply`), stores each PDF through
`raw_store` and inserts `doc` + `doc_page` rows with the FTS kept in step; `--apply` on a copy of
`D:\RealityEngine\p20\p20new.db` added 14 of the 16 linked stubs and the PIDILITIND and APOLLOTYRE missing calls
(16 documents, 300 pages, 0 skipped). The method, the per-company table and the tests are in
`docs/PILOT3_BLUEPRINT.md` section 9l. Follow-up 9 Nov: `BSEClient.fetch_corporate_announcements` now reads every
50-row page up to `ROWCNT` (it read page 1 only), and `bse_candidates` also tries *Analyst / Investor Meet - Outcome*
PDFs that read as a call (HAVELLS files transcripts that way); 7 tests in `test_linked_transcripts.py` + 3 in
`test_bse_announcements_paging.py`. 16 held call transcripts were typed `announcement` across p20/u8/q12 (T-159); on
10 Nov 2026 `docs_collect` retypes 15 of them from their pages (`docs_collect.reconcile_doc`, section O3), measured
read-only against the four stores.


## 7. Run ledger (Owner, 11 Nov 2026)

Why: progress stalled twice without a record of where the time and the errors went. Every run of every model is now
recorded in one SQLite file, `D:/RealityEngine/ledger/ledger.db`, by `reality_engine/scripts/run_ledger.py` (test
`reality_engine/tests/test_run_ledger.py`).

- **What is recorded.** `run`: one row per dsh/Beam worker or grader job, Claude session, answer run and reader run:
  model, host, ticket, start, seconds, outcome, tool calls in total and by tool, and how many went through the
  reality-data MCP tools (`mcp_calls`), raw SQL (`sql_calls`), or data read outside the MCP tools (`workaround_calls`:
  sqlite/duckdb opened from a shell, a raw PDF read), tool errors, file writes, model steps, tokens, and the review
  row from `tasks/efficiency/worker_reviews.jsonl`. `tool_call`: every call with its category and argument (300
  characters). `answer`: per question: tools, raw SQL used, seconds, grade, `workaround_reason`, `gap_class`,
  `gap_note`. `reader_page`: per page of a transcription run. `gap`: each gap found, its evidence, fix and ticket.
  `note`: disclosures and decisions (a test set seen by a fix, a score fitted to its own questions). `ingest_offset`:
  the byte offset, size and mtime each transcript/events file was ingested to, plus the carried-forward pending state
  (T-242).
- **When.** The project Stop hook (`session_hooks.py stop`) runs `run_ledger ingest-hook [transcript]` (every worker job,
  then the current Claude transcript) as one hidden child with `CREATE_NO_WINDOW` and no shell at each stop. The first
  version used `DETACHED_PROCESS` + a shell, which opened a console window on the MSI at every stop (fixed 11 Nov) (log `D:/RealityEngine/ledger/ingest.log`). Answer and reader runs are ingested
  when they finish (`ingest-answers <dir> --run-id --set`, `ingest-reader <dir>`); gaps and disclosures are written as
  they are found (`gap`, `note`).
- **Answer workers.** `pilot3/answer_record.py` refuses an answer that used raw SQL without `workaround_reason` (what
  the typed tools could not return); `gap_class` / `gap_note` name the data gap behind it. These fields reach the
  ledger's `answer` table.
- **Report.** `python -m reality_engine.scripts.run_ledger report` writes
  `D:/RealityEngine/reports/<date>_run_ledger.xlsx` (runs, by kind and model, answers, workaround reasons, gaps, gaps
  by class, reader pages, notes).
- **Backfill on 11 Nov.** 521 worker jobs (455 workers, 66 graders), 76 Claude sessions, 7 reader runs, 4 answer runs
  (T-179). Worker tool calls 57,596: MCP 5,704, raw SQL 4,534, data read outside the MCP tools 2,659.
- **Control-char regex fix (T-241, 24 Nov 2026).** `ingest_dsh` in `reality_engine/scripts/run_ledger.py` had
  literal `0x08` backspace bytes in `r"\x08grad(e|er|ing)\x08|review"` after a shell heredoc ate a backslash from `\b`,
  causing grader runs whose goal lacked `"review"` to be logged as `kind='dsh_worker'`. Replaced the `0x08` bytes with
  `\b` word boundaries, added a `dsh_grader` classification test in `reality_engine/tests/test_run_ledger.py`, and
  added `reality_engine/tests/test_no_control_chars.py` to scan every `*.py` file under `reality_engine/` and
  `plugins/` (skipping `.git`, `worktrees`, `__pycache__`, and venvs) and fail with `file:line` on any control byte in
  `0x00-0x08`, `0x0B`, `0x0C`, or `0x0E-0x1F`.
- **Incremental ingest (T-242, 26 Nov 2026).** `ingest_claude` and `ingest_dsh` in `reality_engine/scripts/run_ledger.py`
  stopped re-reading whole files at every stop (a session transcript is tens of MB; the ingest-hook process used ~13% CPU
  on 25 Nov). The `ingest_offset` table
  holds the byte offset each transcript/events file was read to, so only the appended tail is read with a binary seek
  and only complete lines are taken -- a half-written last line waits for the next stop. The run's calls, tokens,
  thinking steps, first/last timestamps and pending tool-call ids are carried forward in `state` (JSON) and merged with
  the new lines, so the rows equal a full re-read, including a `tool_result` written after an earlier stop closing its
  call. A file that shrank, or whose mtime went backwards, is taken as replaced: it is read from 0 and the run's rows
  are rewritten under the same keys, so ingests stay idempotent. Ceiling: a producer that rewrites a file in place to
  something larger is indistinguishable from an append (the session transcript and the dsh events file are both
  append-only today); add a leading-bytes fingerprint if that ever changes. Tests in
  `reality_engine/tests/test_run_ledger.py`: `test_ingest_claude_reads_only_appended_lines`,
  `test_ingest_claude_incremental_matches_a_full_ingest`,
  `test_ingest_claude_resets_when_the_transcript_is_replaced`, `test_ingest_dsh_reads_appended_events` (8 pass).


## Telegram priority build queue (T-214, 15 Nov 2026)

Owner 14-15 Nov: stores are built on demand per company, Telegram companies first. Refresh the source topics (read-only
on Telegram, a copy of the Telethon session `telegram_session` in `reality_engine/data/`; it lives on the PC, where Telegram fetching runs, never in git): `python reality_engine/scripts/tg_backfill.py
--topics 7,683` (Big Orders, PEAD), `python reality_engine/scripts/tag_telegram_posts.py`, `python -m
reality_engine.scripts.tg_company_mentions --topics 7,683 --no-download` (writes `tg_company_mentions` and the
git-ignored `reality_engine/data/tg_company_isins.json`). PEAD posts are image cards; their header (PEAD score, forward
PE, quarter, NSE symbol or BSE code, company, MCap) is cropped and stacked 12 per sheet and read by Haiku subagent
sessions (about 43k fixed + 7k per sheet, 5-6 sheets per session). Working files and the 93-company
`build_queue.csv` live in `D:/RealityEngine/tg_build/` (private, never GitHub); tier rules and the pre-build fix order
are in `tasks/handoff/T-214_TG_BUILD_PLAN.md`.

- **T-214 HP OCR night (16-17 Nov 2026).** Owner lent the HP until 06:00 IST. `reality_engine/scripts/tg_hp_ocr_night.py
  --root <measure root> --until 05:40` walks the built stores (`cNN/routes.csv` present, no `cNN/ocr/ocr_textrec.db`)
  in order, seeds `cNN/ocr/ocr_<SYM>.db` with one empty `ocr_page` row per `routes.csv` `needs_ocr` page (no or
  jumbled text layer; `ocr.pending()` alone sees only the no-text pages: c01 38 of 103), then `hp_ocr plan`,
  `run --fresh` (without `--fresh` the HP resumes and returns the previous batch), `fetch` into
  `cNN/ocr/ocr_textrec.db`; ledger `<root>/hp_ocr_night.jsonl`. A failed store is retried twice after a pause (the
  console-lock probe once answered -1 transiently); at the stop time it runs `hp_ocr cleanup` (package kept). c01:
  109 pages, 1 error, 134 s with the PDF copy. Merging the OCR text into `pages.db` is a later repair step.
- **T-220: build efficiency pass (16 Nov 2026, Wolf).** cProfile of the build parts on a c05 copy (4,747 pages;
  parts share of build time on the ten stores: docs_collect 26 %, comparatives 25 %, stores 17 %, kpi 15 %); every
  change is output-identical (c05 copy: 42 tables row-for-row equal, ids and part-stamp hashes aside; 80-page
  route CSV byte-equal). (1) `gap_loop.prepare` `results_quarterly`: SQLite does not push `WHERE isin` into the
  aggregate view `quarterly`, so each read aggregated all 111k filings of results_xbrl.db (13-47 s); the spec now
  writes `{view:quarterly where f.isin IN (...)}`, which `_filtered_view` expands into the view's own SELECT with
  the filter before its GROUP BY (0.02 s, same rows and types). (2) `comparatives._fuzzy_score`: 3.3 M
  SequenceMatcher calls were ~95 % of the part; `_ratio` caches the ratio and `_ratio_cap` skips a pair whose
  length bound cannot pass 0.74 or beat the best (part 137 s -> 10 s under the profiler). (3) `kpi._page_bases`
  reads page_entities.yaml once per process (1,269 loads, 8 s). (4) `raw_store.RawStore` loads its 290k-row Drive
  manifest on the first lookup that needs it, not in `__init__` (3-16 s per process whose files are on disk),
  under a lock with the flag set after the load (the read-only review caught a race: a second page_reader thread
  saw an empty index during the first load; a failed load is retried on the next lookup).
  (5) `v2.page_route.run` downloads a Drive-only PDF at most once per document (`_pages_prefetched` inside the new
  `RawStore.keep()`: fetched on the first page that needs it, reused for the rest, deleted at the document's
  end) instead of once per page; full c05 route with its PDFs on Drive 596 s -> 122 s, CSV byte-equal. A first
  version prefetched every document up front and was slower (1,167 s): most documents are routed from stored
  text alone. T-242 (26 Nov): `v2.observations.run` gets the same one-download-per-document through
  `RawStore.shared_cache()`, a thread-safe cache (per-file lock, in-use refcount, LRU cap), because `keep()`
  swaps instance state and cannot be used from 30 workers. (6) `docs_collect.connect_out` sets `synchronous=NORMAL` under WAL (one commit per document cost 0.25 s).
  Not changed (measured, open): the stores part re-downloads every shareholding XBRL from Drive on each rebuild
  (92 s of 117 s on c05; T-241 below removed its own 807-file parse, not the download); `kpi.parse_periods` 14 s
  (cache hit rate not measured); `RawStore.walk` sorts the whole manifest per call.
- **T-241: two-company build-speed pass (23 Nov 2026, Wolf).** cProfile on copies of `tg_build/full394/c01`
  (RAILTEL, 3,654 pages, 371 raw files) and c27, one step at a time in-process, same `pages.db` and truth
  snapshot before/after. Top cumulative wall per step (c01): docs_collect `page_get_textpage` 183 s,
  `fz_load_page` 169 s, `fz_open_document` 91 s (3,654 pages); stores `_shp_parsed` 123 s (of which the rclone
  Drive wait 75 s and `parse_shp_xbrl` 38 s over 807 files); kpi `page_get_textpage`/`fz_load_page` 83 s (572
  pages) and `parse_periods` 34 s; route `page_get_textpage` 177 s, `fz_load_page` 165 s, `fz_open_document`
  107 s, `JM_make_textpage_dict` 73 s (the second extraction `pdf_words_of` makes only to learn a page's text
  direction), `Path.resolve` 29 s, 34,587 sqlite `execute` calls (two store connections per page), and
  `reference_geom.word_value` 55 s (2.7 M calls). Fixed, output-identical: (1) `pilot3.stores._shp_parsed`
  parsed all 807 SHP XBRL files of the shared pilot folder for every company while `build_shp` keeps only its
  own ISIN's rows; it now parses a file only when the profile's `shp_index` names it or its bytes print one of
  the profile companies' ISINs (c01: 807 -> 21 files). (2) `v2.page_route` reads a document's `doc` row and
  `doc_page` texts once per document, passes the source key to `page_words.words_for` (which no longer opens the
  store when it is given), and `page_words.open_pdf` keys its cache by `abspath`+`casefold` instead of
  `Path.resolve()`; `reference_geom.word_value`/`_is_num` (pure string functions) are memoised and
  `reference_pages._norm_value` compiles its bracket regex once. (3) `kpi` precompiles its per-call
  `other[s]?`/digit/FV regexes. The unavoidable part is PyMuPDF page parsing in docs_collect, kpi and the route.
  CPU seconds per step, c01 (same inputs; `make_profile` unchanged): docs_collect 47.8 -> 47.8, stores 29.4 ->
  7.9, kpi 67.2 -> 64.4, route 195.4 -> 142.9; the 13 parts 121.6 -> 97.3, the whole recipe (docs_collect +
  parts) 169.4 -> 145.1, with the route 364.8 -> 288.0 (-21 %; stores alone -73 %, route -27 %). Wall on this
  laptop is I/O-bound (D: raw PDFs) and was not used as the measure.
  Equality: both companies rebuilt from an empty store with the new code; every table equal under
  `SELECT * ORDER BY every column` (c01: doc 357, doc_page 3,654, kpi_series 160, shp_category 403; c27: 189,
  2,200, 709), and c01 `routes.csv` byte-equal to the HEAD route (3,654 rows). Excluded from the table compare:
  `part_stamp` (the build's own code/input fingerprints) and `schema_meta.migrated_at` (the migration clock).
  Tests: `test_pilot3_shp_drive.py` (a pilot file of another company is not parsed; one that prints the ISIN
  still is), `test_v2_page_route.py` (the per-page and per-document reads agree; `words_for` skips the store;
  the PDF cache keys case-folded paths), `test_v2_reference_geom.py` (the memoised functions), plus the T-214
  gate below. Files: `reality_engine/pilot3/stores.py`, `reality_engine/pilot3/kpi.py`,
  `reality_engine/v2/page_route.py`, `reality_engine/v2/page_words.py`,
  `reality_engine/v2/reference_geom.py`, `reality_engine/v2/reference_pages.py`; tests
  `reality_engine/tests/test_pilot3_shp_drive.py`, `test_v2_page_route.py`, `test_v2_reference_geom.py`.
  Full equality/timing sheet: `.tmp/t241/EQUALITY.md` on the worker branch.
- **T-214 step 3: the 10-company measured script-only build (15 Nov 2026).**
  `reality_engine/scripts/tg_measure_build.py` runs one company at a time through the T-208 recipe above
  (`make_profile` with `--window-start 2024-04-01 --compute-start 2019-01-01`, `docs_collect --profile`, then
  `build --profile <json> --out <root>/cNN/cNN.db --part <part>` for the 13 parts), each step a subprocess with
  `CREATE_NO_WINDOW` and no shell. No OCR, embedding or model read is run. Per step it records wall seconds, return
  code and the peak RSS of the child tree (psutil, one sample a second); a tree over `--ram-gb` (default 4 GB) is
  killed and recorded `ram_stop`, one over `--max-part-minutes` (default 40) is killed and the run stops. Each
  company gets `<root>/cNN/` (`cNN_profile.json`, `pages.db`, `cNN.db`, `b_<step>.log` per step, `routes.csv`,
  `parts.csv`, `cNN_measure.json`); the run writes `<root>/pilot10_measure.csv` (one row per company) and
  `<root>/parts.csv` (company x step) and copies the measure CSV to `D:/RealityEngine/tg_build/pilot10_measure.csv`
  (the ticket's accept path). A company whose measure JSON exists is reused, not rebuilt, unless `--force`:
  ```
  python -m reality_engine.scripts.tg_measure_build --root D:/RealityEngine/tg_build/measure10
  python -m reality_engine.scripts.tg_measure_build --root D:/RealityEngine/tg_build/measure10 --only 1 --force
  ```
  Columns. Measure: `company, symbol, sector, raw_ok_files, raw_ok_mb, docs, pages`, the four routes
  (`route_no_figures, route_needs_ocr, route_table_or_chart, route_text_ok`), `table_or_chart_share`,
  `tc_pages_xbrl_covered, tc_xbrl_share` (a results document counts as XBRL-covered when its filing date is 15-100
  days after a `fin_quarter_xbrl` period end the store holds), `store_mb, db_bytes` (db + WAL), the row counts of
  `fin_quarter_xbrl, fin_quarter_printed, kpi_series, guidance, transcript_statement, shp_category, price_delivery`,
  `wall_s, build_s, route_s, peak_rss_mb, failed, failed_tail5, log_dir`. Parts: `company, symbol, part, seconds,
  rc, peak_rss_mb, ram_stop, timed_out, log, tail5` (`make_profile` and `docs_collect` are rows too: 15 steps per
  company).
  Result, the first ten companies of the queue, all 150 steps rc=0, no `ram_stop`, no timeout: 1,834 ok raw files /
  4.36 GB -> 1,813 docs (the 21 `concall_audio_link` rows are not documents) and 24,925 pages -- 4,861
  `no_figures`, 3,176 `needs_ocr` (12.7 %), 16,066 `table_or_chart`, 822 `text_ok`. **Per company, median
  (max):** wall 263 s (374 s), of which the 15 recipe steps are 183 s (259 s) and the route measurement 81 s
  (119 s); peak child RSS 339 MB (377 MB); store 17.4 MB (25.3 MB); pages 2,394 (4,747); docs 163 (352);
  `table_or_chart` share 0.66 (0.76). Ten-company totals: 44.0 min wall, 165 MB of stores. **Table/chart pages the
  XBRL already covers: 1,460 of 16,066 (9.1 %), per-company median 7 % (max 32 %)** -- the other 14,606 are the
  batch's on-demand model-read pool, and the 12.7 % `needs_ocr` pages need an OCR/image-read budget. Sector keys
  `make_profile` picked are recorded, not fixed: four companies `unknown`, the other six in a family. Findings for
  the batch (not build failures): one store holds no `fin_quarter_xbrl` row at all (printed comparatives only) and
  five have no `guidance` row.
  Test: `python -m pytest -q reality_engine/tests/test_tg_measure_build.py` -> 9 passed (the peak-RSS sampler on a
  fake part, `ram_stop`, timeout, last-5-lines on failure, a `parts.csv` and a `pilot10_measure.csv` row, plus the
  T-232 part/doc-type filters and the deck manifest below).

- **Raw files to Drive without a build (`raw_only_to_drive`, T-241, Owner 24 Nov 13:35: "Don't worry about the store
  build ... Just download their files and send them up onto Google Drive").** `python -m
  reality_engine.scripts.raw_only_to_drive --delete --poll 300 --listing-dir C:/RealityEngine/tg_build/raw_only/drive_index`
  takes every ISIN of the history fetch manifest with no `pending` row left and moves its `status='ok'` files still on
  disk and older than `--min-age` (900 s) in one batch per pass (`--max-files` 20,000): raw_to_drive hash, compare,
  upload, delete only when md5 and size are on Drive. It never touches stores or `to_drive.db`; a later build reads the
  files back from Drive through `raw_store`. First pass 24 Nov 13:46: 676 files, 1.2 GB. Log
  `C:/RealityEngine/tg_build/raw_only/raw_only.log`. Tests `reality_engine/tests/test_raw_only_to_drive.py`.
- **Ops gate: Owner's operating rules as checks (T-241, 24 Nov 2026; cut to what can be checked, T-253, 5 Dec 2026).**
  `reality_engine/scripts/ops_gate.py` reads `ops_rules.json` (each rule carries its source; edit only on Owner's word)
  and prints one `RULE <name>: ...` line per breach (exit 1) or `ops_gate: ok`: `heartbeat` (job_watch sees live work -
  a runtime job or a `job_watch add` registered process - and there is no live `job_watch wait` of THIS account; waiter
  files record `owner`, the account's config folder; with nothing live, nothing is asked), `readers` (two running
  `v2.observations` readers share one `--out`, or `read_gate.pending_checkpoints` reports an ungraded checkpoint, or a
  failed one with no `ckpt_NNNN.fix.md` under 24 h old naming the fix and its owner, for any output in `out_globs` or any
  `--out` of a running reader), `quota` (a listed account's weekly use more than 10 points behind a straight-line pace to
  its target, or a 5-hour reading at 90%: hand work over; no account is listed since T-253), `ssd_only` (MSI only: a
  `.db` or `.db-wal` under `D:/RealityEngine`, up to 3 folders deep, changed in the last hour outside the allowed and
  skipped folders; junctions such as `tg_build` -> C: are not followed) and `ssd_budget` (T-248, below).
  **Removed by T-253 (Owner 5 Dec: laptop `user5` is main, workers only through T3 Code, HY4 Flash paid):** the
  always-on `hy4_always.sh` loop rule, the `idle` rules (no dsh job off-peak, no agy job in DeepSeek peak), the
  `reportees` limit of 4 code workers (dsh/agy counts; `running_dsh`/`running_agy` are gone) and the Wolf/Eagle quota
  windows of 24-26 Nov. T3 `delegate_task` runs are not visible to these scripts, so no rule pretends to count or watch
  them; on the laptop they blocked every Stop. The Stop hook (`session_hooks.py stop`) blocks once on these lines after
  its job checks; `cached_check` reuses a result for 5 minutes (`.tmp/ops_gate_<account>.json`). Tests
  `reality_engine/tests/test_ops_gate.py`.
  **Pause (T-245, 27 Nov 2026):** while `D:/RealityEngine/hy4_out/OPS_PAUSED.txt` exists (`ops_gate.PAUSE_FILE`; first
  line = reason), `paused_reason()` makes `check` skip the checkpoint-grade rule - a stop Owner ordered is not a breach;
  heartbeat, two-readers, quota, ssd_only and ssd_budget still run. Test `test_pause_file_quiets_the_grade_rule_only`.
- **hy4 raw replies kept (`page_reply`, T-241, 24 Nov 2026).** Every page `observations.run` reads stores the reader's raw
  JSONL reply in `page_reply(doc_key, page, fingerprint, raw, read_at)` (`fingerprint` = `<doc_type>:<read_gate
  fingerprint>` of the prompt that wrote it), so a parse or row-guard fix is re-applied offline by re-parsing, not by
  paying for the page again. Outputs read before 24 Nov 14:00 have no replies (the first v2 checkpoint, fy27_v2
  ckpt_0001, failed on number rows: 15/29 right, Wolf).
- **hy4 read gate: maker-checker-verifier (T-241, Owner 24 Nov 2026).** `observations.apply_prompt_choice` sets `--transcript-prompt` on both `__main__` and the imported module, since `python -m` makes two module objects and the gate reads the imported one. `reality_engine/v2/read_gate.py`, called by
  `observations.run` (scoped `--only` runs too). (1) A run that would take an output DB's `page_read` ledger past 200
  pages needs, for each doc type, an entry in
  `reality_engine/v2/read_gates.json` at the CURRENT reader fingerprint (sha256 of `observations.template_for(doc_type)` + reader id):
  a `pass` from a reviewer who is not the prompt's author with >= 60 hand-read rows (`read_gate record`), or a
  `override` by Owner with a reason, his quoted words (`--quote`) and optional `--scope` (the exact output DB stem, e.g. `obs_transcripts_fy27`; `_v2` is a different output) (a substring of the output DB path); a later `fail`
  withdraws a pass, and any prompt edit changes the fingerprint so earlier passes stop counting. (2) Every 2,000
  pages in an output DB's `page_read` ledger write `<out>.audit/ckpt_NNNN.jsonl` (60 seeded rows) and STOP the running
  read (`stopped`); the next run on that DB refuses to start until each checkpoint has a `pass` grade (`read_gate grade --ckpt ... --verdict ...`).
  A refused run prints `GATE: ...` and exits 3; `.tmp/hy4_always.sh` then moves to the next job.
  **Every 5th checkpoint (T-246, Owner 27 Nov 2026):** `read_gate.grade_needed(out, k)` - an output whose last
  2 graded checkpoints passed needs a grade only at every 5th checkpoint (`GRADE_EVERY`, i.e. every 10,000 pages);
  any fail among its last 2 grades (or fewer than 2 grades) means every checkpoint is graded again, so failing and
  just-fixed outputs (AR, results today) are graded each time; skipped samples stay on disk for surprise audits and
  `pending_checkpoints` (hence ops_gate) leaves them out. (3)
  `read_gate status --out <db>` shows gates, pending checkpoints and ledger counts; the managers' 25-minute heartbeats
  grade pending checkpoints (never the reader's author). First entries 24 Nov: transcript `fail` (Eagle, 110 rows:
  40 right) and Owner's override scoped to `obs_transcripts_fy27`. Tests `reality_engine/tests/test_read_gate.py`.
- **hy4 resume and page ledger (T-241, 24 Nov 2026).** `--resume` now drops the pages already done *before* the
  `--limit` sample is drawn; it used to sample first, so a fixed `--seed` re-picked the same pages every run and the
  rest of the queue was never read (Eagle's audit: 56.2% of 36,767 transcript text pages had a row; 64 of 67 missed
  facts sat on pages with no row). Table `page_read(doc_key, page, outcome, rows, read_at)` records every page
  read: `rows`, `empty` (every row dropped: cover, disclaimer) or `skip` (nothing to read); those are not read
  again, while errors and parse failures stay unrecorded and are retried. Coverage = rows in `page_read`
  over the doc pages. Tests `test_ledger_pages_are_not_reread_but_errors_are`, `test_resume_samples_from_unread_pages_only`.
  T-242 (24 Nov, `reality_engine/v2/observations.py`): a transcript v3 window is ONE call over 5 pages, so a page
  with no row of its own (cover, disclaimer, registered office, signature) is `no_rows`, not a reply failure --
  `process_window` returns `reply_ok` (the CALL's reply parsed), `win_out_tok` and `last_row_page` per page, and
  `missing_pages` treats `no_rows` as done. Only a whole reply that is empty or unparsable, or a cut-off tail
  (`win_out_tok` >= 15,900 and the page at or after the last page that gave rows: ACCORD p10, a 65,606-char reply),
  counts as a parse failure and is retried. `reply_fail_share` = (parse_failures + errors) / pages ATTEMPTED
  (`read + no_rows + parse_failures + errors`), not / selected: the fy27_v3 run of 23:07-23:21 printed 0.145
  (392 of 2,701), and 390 of those 392 were pages inside a reply that parsed, 353 of them transcript pages 1-2.
  Tests `reality_engine/tests/test_transcript_window.py` (8).
- **Bulk hy4 reads fetch each Drive PDF once (T-242, 26 Nov 2026).** Four 30-worker readers measured 5-10
  pages/min while the model call was 7-13 s and rclone is fast: every page reached `raw_store.local` twice
  (`page_words.words_for` and `page_reader._page_image` -> `reference_pages`), so each page downloaded the whole
  deck/results PDF again, and 60 `rclone copy` processes were alive at once. `observations.run` now wraps its
  `ThreadPoolExecutor` in `raw_store.default_store().shared_cache()` and submits pages in `(doc_key, page)` order,
  so one document's pages are read while its one fetched copy is hot; the `--recheck` path keeps its
  `_kept_pages` -> `keep()` per document. `RawStore.shared_cache` is thread-safe where `keep()`/`prefetch()` are
  not (they swap instance state): a per-file lock, so concurrent callers of one file wait for the single fetch;
  an in-use refcount, so LRU eviction above `max_bytes` (3 GiB) never deletes a file a page is reading; and the
  `raw_fetch_*` folder deleted on exit, also on an exception, as the Drive-only rule requires. Outside the block
  `local` is unchanged. Tests `test_shared_cache_fetches_one_drive_pdf_once_for_eight_threads` (8 threads x 5
  pages = exactly 1 fetch), `test_shared_cache_evicts_the_least_recently_used_file_above_the_cap`,
  `test_shared_cache_removes_its_folder_on_exit_and_on_error`; `test_observations.py` 172 passed. Not measured on
  a live run yet.
- **hy4 output DB locking (T-241, 24 Nov 2026).** `v2/observations.py` opens its `--out` database with a 120 s
  sqlite timeout: a row count run against the live output DB once killed a run at commit ("database is locked").
  Read a live output DB with short queries only; `--resume` re-reads any page whose rows were not committed.
- **Transcript prompt v2 (T-241, 24 Nov 2026, Eagle).** `--transcript-prompt v2` (default `v1`) reads transcript
  pages with `PROMPT_TRANSCRIPT_V2`: the prompt is told the call's own quarter (`call_quarter(known_at)`: the last
  quarter that ended before the filing month, e.g. filed 2024-08-09 -> `Q1 FY25`) and resolves "the quarter",
  "this year", "H2", "next year" into fiscal labels (`Q1 FY25`, `H1 FY25`, `9M FY25`, `FY25`); a comparison figure
  keeps its own period; the printed words go to `period_source`. A number row now also carries `high_text`
  (-> `value_high`), `sign` (`-` -> negative `value`, `direction='down'`, only when the measure or unit is a movement:
  `SIGNED_MEASURE` = growth / change / yoy / qoq / bps, so a level such as inventory days is never negated) and
  `speaker`. The prompt drops analyst figures and arithmetic, dates, years, list markers, postcodes, ratings and
  hypotheticals as values, and sets basis only when the sentence says it. A v1 reply carries none of the new keys,
  so v1 rows are unchanged. A/B on 40 pages of 8 seed-241 calls (pages 3-7), 40 seeded number/guidance rows per arm
  hand-graded: v1 11 right / 21 partial / 5 wrong / 3 junk, v2 23 / 9 / 5 / 3; fiscal-label periods 21% -> 81% of
  rows, speaker on 0 -> 54%; fact recall on those pages 70 vs 69 of 72. After the first round the prompt also gives a comparison figure its own period (`Rs. 857 crores in H1 FY '24` -> `H1 FY24`) and drops dates as values; patched re-run (`ab_v2c`): 79% fiscal-label periods, speaker on 58%, 40 ranges with `value_high`, recall 69 of 72. Wolf's independent grade of v2c (60 rows, seed 2411): 32 right / 21 partial / 7 wrong / 0 junk, not a pass; all 7 wrongs were figures that are not the company's own. v2d adds `claim_type` (company_actual / company_target / third_party / hypothetical / expectation / ask): hypothetical, expectation and ask numbers are not stored (`NOT_A_COMPANY_FIGURE`; the statement keeps them), a third-party number gets `entity_scope='industry'`, and only a company_target is guidance. Also: a printed `%` keeps unit `%`; a transcript number takes the LAST standalone/consolidated word before it on the page (`section_basis`), then the reply's basis; `_scale_factor` reads 'lakh crore' as 1e12 (all readers; it returned no scale before because two words matched). Wolf's grade of v2d (60 fresh rows, seed 2412): 38 right / 13 partial / 4 wrong / 5 junk, fail against the proposed bar (wrong+junk <= 5%, right >= 70%). v2e: the prompt splits 'decreased by 8 to 69' into a level and a change and gives a 'from 12% to 20.4%' start value its earlier period; it bans counts (agendas, fronts), technical specs (160 km/h, 2x25kV) and vague durations; growth is a growth measure, a company-wide amount its level, revenue.mix / mix.share only for one named segment, product, geography or customer; a forward target is guidance; the speaker is whoever said the sentence. Script guards: a label ending in a change verb + 'by' ('have decreased by') turns a level measure into `NEW:<measure>_change` (negative on a fall; `BY_CHANGE_RE`); `section_basis` runs for every v2 transcript row (`transcript_v2`) and skips a comparison mention ('better than standalone performance', `COMPARED_BASIS_RE`). Three regexes (`\b` in `SIGNED_MEASURE`, `COMPARED_BASIS_RE`, `BY_CHANGE_RE`) had been written through a shell that ate one backslash and held backspace characters; a test now fails on any control character in the reader source. v2e re-run (`ab_v2e2`, 40 pages): fiscal periods 84%, speaker 63%, basis on 121 rows, ZENTEC's consolidated 158 cr / 64.70 cr now consolidated, MUFTI 'decreased by 8' = `NEW:inventory_days_change` -8, no spec or agenda counts, recall 69 of 72. The read gate (`read_gate.py`) needs an
  independent pass at v2's fingerprint before a bulk v2 read. Tests `reality_engine/tests/test_transcript_prompt_v2.py`.
- **Statement fixes from the v3 spot check (T-242, 24 Nov 2026, Eagle).** At 1,436 pages of the live fy27_v3 run, verified statements held 79 with no speaker, 43 ending in '?' (analysts' questions) and 19 stored twice. `obs_speaker.attach_statement_speakers` now also marks a passage that ENDS in '?' unverified (`question_end`; a manager's "Why? Because ..." inside an answer is kept) and drops a second identical (doc, page, speaker, text) statement; `process_window` (the live v3 path) calls the same pass, which the 5e3e33e0 merge wired only into `process_page` and `--reparse`. Measured by `--reparse` of a copy (C:/RealityEngine/t242/v3_spot1_fix.db): verified statements 4,145 -> 3,973, verified with no speaker 79 -> 0, ending in '?' 43 -> 0, duplicates 19 -> 0. Tests in `test_obs_speaker.py`. Then (fy27_v3 ckpt_0001 grade, W = AMTECH p9 where the page's own turn labels are shifted): a statement whose speaker matches the doc's analyst roster and not the management pool is unverified `speaker_is_analyst` (the analyst list drops anyone the pool also holds); on the spot copy it unverifies 6 statements, all analysts' (v3_spot1_fix2.db). And (394_v3 ckpt_0001 J, NLCINDIA p1): a statement on pages 1-2 worded as the filing letter ('for your information and record', 'kindly take on record', 'Regulation 30', 'enclosed herewith') is dropped (`_FILING_LINE_RE`); a company secretary's real opening remarks stay, since only the letter's wording counts (Wolf). On the live v3 DBs it matches 8 statements, all letter text. And (fy27_v3 ckpt_0002: 2 W were a speaker carried past an in-document hand-over, 1 J a greeting): every statement is checked against the printed label before it (`attribute_document`); when both the model's speaker and the label are full management names on the roster and differ, the label wins (`speaker_model` keeps the model's name). Without a roster nothing is relabelled: a hand-over just before the passage to someone else (`handover_conflict`: 'over to you, X', 'hand over to ... X', 'invite X'; nicknames and titles ignored) or a different last printed two-word label (`last_label_before`; analysts', moderators' and cover-letter labels ignored) makes the row unverified (`speaker_handover`, `speaker_label_conflict`). A passage made only of greetings, thanks and hand-overs is dropped (`greeting_only`); a sentence counts as a greeting only when what follows the phrase has no figure and at most 8 words ("Thank you, User6, it is approximately INR5,400 crores..." is kept), and call-logistics lines ("I'll come back into the queue", "that is all from my side", "all the best for the coming quarters") count too (394_v3 ckpt_0002 J; live v3 DBs: 36 of 39,512 statements). On the graded checkpoint: both W and the J fixed, 0 R lost; on the 1,436-page spot copy: 17 relabels, about 10 rows newly unverified, 4 greeting passages dropped (v3_spot1_fix5.db). And (fy27_v3 ckpt_0003, all 4 J boilerplate): `greeting_only` now also drops an opening welcome of any length when the sentence says 'welcome' and holds no figure (a fiscal-period label like Q2FY27/H1FY27 is not a figure), an optional leading Now/So/And/With that before a hand-over ('Now I hand it over to Mr. ...'), 'good night', thanks for joining/attending/taking the time, and closing housekeeping ('keep you posted', 'send your questions', 'audio recording/transcripts uploaded or available on the website', 'looking forward to', 'stay safe/healthy', 'I hope you ...'). Sentence splitting keeps a title's dot ('Mr. Sohoni') inside its sentence; only a short greeting's tail is length-checked, and any one sentence with a figure keeps the passage. Tests `test_ckpt_0003_housekeeping_and_welcome_passages_are_dropped` and `test_welcome_or_housekeeping_with_a_number_is_kept`; on the fy27_v3 DB it drops 10 of 15,517 verified statements (0.06%), all greeting/logistics, none an answer; transcript fingerprint stays 2fae7ddac53e (v3).
  - **Narrowed `question_end` (`obs_speaker.question_passage`, T-242, 25 Nov 2026).** A passage ending in `?` now unverifies only when it has <= 2 sentences or at least half its sentences end in `?` (a trailing courtesy/tag question like `right?`, `Is that helpful?`, `Am I able to answer your question?`, `Does that answer your question?`, `What was your (second/next) question?`, `isn't it?`, `no?` never counts towards the half), keeping multi-sentence management answers verified. Eagle review: a last sentence that checks a reading ("is that correct?", "is my understanding right?") always flags the passage (an analyst, Wolf 394 #80805), and "Have a good night" / "good night" is call logistics for `greeting_only`. On fy27_v3_r1.db 145 of the 298 question_end rows stay flagged.
  - **Pleasantries, question praise, defer/hand-over and generic speakers (`obs_speaker.py`, T-242, 25 Nov 2026).** 394 transcripts ckpt_0006 failed 48/8/1/3 on 3 J pleasantry/defer lines and 3 P generic/empty speakers stored verified. `_normalise_ligatures` folds PDF OCR ligatures (`ﬁ->fi`, `ﬂ->fl`, `ﬀ->ff`, `ﬃ->ffi`, `ﬄ->ffl`, `ﬅ/ﬆ->st`, `Ɵ/ɵ->ti`, `Ư->ff`) before matching without changing stored text. `greeting_only` now also drops figure-free sentences that are: thanks plus a welcome to participants or the call (`_THANKS_WELCOME_RE`), praise of a question (`_PRAISE_QUESTION_RE`), or a defer/hand-over (`_DEFER_HANDOVER_RE`: `defer to X`, `hand/pass over to X`, `request/ask/invite X to ...`, `let X answer/take`, `X will answer/take that`) with no substantive clause (`_SUBSTANTIVE_CLAUSE_RE`) after it. `resolve_speaker_name` (`_is_generic_speaker`) and `attach_statement_speakers` mark empty, `Management`, `Company`, `Moderator`, or bare-designation speakers (`CFO`, `ED (Finance)`, `CMD`, `Company Secretary`, etc.) `unverified` with `speaker_generic` unless resolved to a full management name. Measured on 300-page `--reparse` samples (stores untouched): `fy27_v3_r3.db` (305 pages, 1,482 statements) dropped 0, newly unverified 6 (`speaker_generic`); `tx394_ckpt6/snap.db` (318 pages, 1,714 statements) dropped 1 (0.058%), newly unverified 70 (`speaker_generic`); targeted `--reparse` of the 6 evidence calls (87 pages) dropped all 3 J lines and marked LLOYDSME/ASTRAMICRO `speaker_generic` while resolving KTKBANK #8996 to `Srikrishnan H`. Full-DB scan: 0 figure drops, 12/27,951 (0.043%) and 19/55,284 (0.034%) new drops, 0 R rows hit across `regrade_fy27_r3` (48 R), `tx394_ckpt6` (48 R) and `audit_tx394` (49 R); transcript v3 fingerprint unchanged (`2fae7ddac53e`). Tests in `test_obs_speaker.py`.
  - **Closing remarks and after-call deferrals (`obs_speaker.py` `greeting_only`, T-242, 25 Nov 2026, DeepSeek).** Each checkpoint still carried one J closing/deferral line because `greeting_only` needed EVERY sentence to be greeting/boilerplate, so a thanks or an after-call promise wrapped in confidence/governance platitudes survived. `greeting_only` now also drops a figure-free passage whose every sentence is a closing thanks (`_CLOSING_THANKS_RE`: "thank you all/one and all/everyone [for joining/for your time/for your questions]", "wish you (all) a good evening/day", "we look forward to interacting/speaking again next quarter"), a deferral (`_DEFERRAL_SENTENCE_RE`: "(we|I) will (get back|come back|revert) (to you)? (on that|offline|post this call|after the call)", "please reach out/get in touch with our IR/investor relations", "we can take it/this offline"; the preamble reuses `_DEFER_PREAMBLE`) or a generic closing platitude (`_CLOSING_PLATITUDE_RE`: confidence/positive/assurance/mindful/transparent/well-governed/team/committed/endeavour/... with no figure and no `_SUBSTANTIVE_CLAUSE_RE` match), with at least one closing/deferral sentence (`_closing_remarks_passage`). A figure or a substantive clause keeps the passage, and the deferral marker must be present, so "we will get back to growth of 15%" and "get back to growth" stay. Measured in-process over every statement (`tasks/t242_closing_measure.md`): `tx394_v3_r4.db` 55,219 statements -> 14 dropped (0.025%; 3 closing, 11 deferral); `fy27_v3_r3.db` 27,951 -> 14 dropped by the new rule (12 of those already dropped by the old rule, 2 incremental, 0.007%); 0 figure drops and 0 substantive-clause drops; 0 graded R dropped across `regrade_fy27_r3`, `regrade_tx394_r4`, `tx394_ckpt6`, `tx394_ckpt7`, `tx394_ckpt8` and `audit_tx394` (360 graded rows), while KTKBANK #56, ELLEN #17 and ANTHEM #10 are dropped; `audit_txfy27` has no grades file on this laptop, its #10 (the cited J) is dropped and its #17 (the P "But ..." outlook) is kept. The transcript page-prompt fingerprint `12e603811501` (`read_gate status`) and the v3 window prompt fingerprint `2fae7ddac53e` are unchanged (script only). Tests: `test_obs_speaker.py` (36 passed) and `test_v2_guards.py` (18 passed).
  - **Non-call documents, moderator speakers and short content-free remarks (T-242 surprise audit, 25 Nov 2026, DeepSeek).** A 60-row surprise audit of verified statements from the whole-universe transcript run (`C:/RealityEngine/t242/tx_fy27_surprise1/`, 45 R / 9 P / 2 W / 4 J, W+J 10%) found three shapes: a deck/AGM minutes read as a transcript, a company introduction stored under "Moderator", and short content-free remarks. `obs_speaker` now: (1) a transcript is a call only when `call_label_lines` counts at least 3 speaker-label lines across its pages (`Name:`, `Name - Designation:`, role labels `Analyst:`/`CS:`/`CMD:`, standalone names that recur or name a role, and auto-transcript labels with a timestamp before or after the name, `0:05 Ved Krishna:` / `[1:33] Pranay Pasricha:` / `Sachin Srivastava 0:10`); only the label part is checked for digits, never the speech after its colon. A document below 3 is `not_a_call` for every statement and `observations.transcript_pages` skips it. `_is_heading_label` rejects a slide/table heading ("Profit After Tax", "Revenue from Operations") as a speaker, `is_person_speaker` accepts a full name carrying its designation before the first comma/dash ("Mr. Sanjay Wadhwa - Chief Financial Officer, 360 ONE WAM Limited:") but rejects a date/place field word, and `extract_turns` no longer reads a dated line ("Sunday, September 27, 2026 at 11:30") as a designation turn. (2) a statement whose speaker is the moderator/operator (or a name on the document's moderator roster) is unverified `speaker_moderator`. (3) `short_remark_reason` drops a passage of at most 8 words with no figure, no substantive clause and no named entity when it is generic praise ("We have done well", "That's a good point"), a pointer to another speaker or question ("Kedar, I think his question was on products"), or a refer-back sentence ("So that's a meaningful swing", "That is the reason") whose content words are not in `question_context`. Measured in-process over every statement (`tasks/t242_surprise_measure.md`): `fy27_v3_r3.db` 27,951 statements -> 234 touched (0.837%; `not_a_call` 8 statements/3 docs, `speaker_moderator` 52/26, `speaker_not_a_person` 194/10, short remarks 147/81); `tx394_v3_r4.db` 55,219 -> 272 (0.493%; `not_a_call` 7/1, `speaker_moderator` 7/7, no heading speaker, short remarks 272/156). 0 graded R changed across `regrade_fy27_r3` (48 R), `tx394_ckpt6` (48), `audit_tx394` (49) and `tx_fy27_surprise1` (45); `regrade_tx394_r4`/`tx394_ckpt7`/`tx394_ckpt8` have no per-row grades file on this laptop and the rules change no row in them. All 6 evidence rows are dropped or unverified (scoped `--reparse` of the 6 documents, 108 pages). The doc check flags 29/389 fy27 and 25/907 tx394 documents (over the 3% report bar): all are cover letters, one-page exchange filings or empty-text scans, none a call; the 358 fy27 documents holding statements flag 3 (0.84%). v3 fp `2fae7ddac53e` unchanged. Tests in `test_obs_speaker.py` (AGM minutes, auto-transcript timestamps, role labels, heading speaker, moderator, short remarks, and the figure/product/referent counter-tests) and `test_observations.py` (the reader skips a non-call transcript).
- **Transcript prompt v3: windows of pages (T-242, 24 Nov 2026, Eagle; Owner's 17:15 test).** `--transcript-prompt v3 [--transcript-window 5]` reads a call in blocks of 5 pages (pages 1-5, 6-10, ...), one hy4 call per block, with the page before the block shown as CONTEXT ONLY and a header naming the company, call date, the quarter reported, the year-ago and previous quarter and the fiscal year (`PROMPT_TRANSCRIPT_V3` = `TRANSCRIPT_V3_HEAD` + the v2 rules with a `page` key on every object; fingerprint 2fae7ddac53e). `expand_transcript_windows` turns the sampled pages into whole blocks before the read gate counts them; `process_window` splits the reply by `page` into one result per page (its own JSONL in `page_reply.raw`, so `--reparse` rebuilds a page alone; v3 replies get the v2 guards), drops rows of the context page, rows with no page and duplicates, and books the call's tokens on the block's first page. Cost: about 1.2x the pages in input tokens (the context page), one call per 5 pages. Measured before it was built in (5 calls, a blind strict DeepSeek grade, 60 rows per method on the same 27 pages): statements 25/4/0/1 against page-by-page 21/7/2/0, numbers 20/3/7/0 against 18/3/9/0, speaker filled 100% against 76%; report D:/RealityEngine/reports/2026-11-24_whole_call_vs_page.html. A whole call in one call does not fit: a reply holds at most 16,000 output tokens and a 40-page call needs ~70,000. `process_window` passes the call's speaker roster (`doc_speakers`) so guard 14 sees it. Needs its own read-gate pass (60 statements from ~15 fresh calls, non-author) before a bulk run; tests `test_transcript_window.py`.
- **v2 transcript number guards and `--reparse` (T-241, 24 Nov 2026, Eagle).** Wolf's grade of the first fy27_v2 audit checkpoint (2,000 pages, v2e prompt) failed on numbers: 15 right of 29 (statements 30 of 31). Five script guards now run on every v2 transcript row (`transcript_v2`, or a reply carrying `claim_type`), code only, so the read-gate fingerprint stays `e95108f16e65`: (1) `negative_printed`: 'negative', 'loss of', 'minus', 'net loss' in the label or the 25 characters before the value negates a level row ('EBITDA stood at negative Rs27 crore' -> -27; never a measure named *loss* or a movement already signed); (2) `PERIOD_VALUE_RE`: a value that is a period label ('H1FY28', 'Q2', 'FY27') is dropped, numbers and guidance; (3) `is_cover_letter`: a page 1-2 with Scrip/Security Code, 'Sub:' and 'Dear Sir/Madam' gives no rows at all; (4) a `value_high` below the value is dropped ('20% or 10%'); (5) `printed_range_high`: with no `high_text`, the upper end printed right after the value ('$23 billion to $25 billion', '60% to 65%'; must exceed the low and be under 20x, and both ends share a unit: 'PAT rose by 11% to INR34.5 crores' is a growth and a level, never a range, a false range the first --reparse of 394_v2 caught) fills `value_high`, for guidance from its sentence first. `--reparse --baseline <db with page_reply> --out <copy> --stores ... [--only sel.json]` (`reparse_db`) rebuilds the selected transcript and annual-report pages' rows from the stored raw replies with today's parsing and guards, with no model call and no read gate; v2 guards apply when the reply's `page_reply.fingerprint` names the v2 prompt; `page_read` is updated; an annual-report page is rebuilt with the reader's own inputs (text layer, words, deck as-of/basis, the stored `page_ocr` text) and its statement lines then pass `apply_ar_statement_gate` (T-242, see the annual-report statement gate entry); deck pages are counted, not re-parsed (they also need words/OCR). Pages read before `page_reply` existed (fy27_v2 ckpt_0001) cannot be re-parsed. T-242 (Wolf's grade of the first re-parse, seed 2424: 40/15/2/3 of 60) added four more: (6) `inner_range`: a range printed inside one value_text ('40%-45%', '40-45%', 'INR310 to INR320') sets value and value_high (high must exceed the low, so '2024-25' is no range); (7) a number row whose label is only 'to', 'Rs.', 'INR', 'upto' (`BARE_LABEL`) AND whose value is printed right after a range start ('310 to INR320', `RANGE_START_RE`) repeats the range's upper end and is dropped; (8) `FRACTION_RE`: '1/3' is 33.33 %; (9) a `nim` row whose label or the 60 characters before it say cost of funds / borrowing at (`COST_OF_FUNDS_RE`) becomes `cost_of_funds`. Forward ranges stored as number rows ('will be 18-20%') need the prompt, not a script: left for v2f. Wolf's grade of the second re-parse (seed 31337: 38/15/3/4 of 60; verified rows alone 20/4/0/1) added: (10) `word_fraction`: '14 and a half percent' is 14.5 (also 'and a quarter', 'three quarters'); a range's sign flips as a whole, both from hy4's `sign` field and from guard 1, and guard 5 reads the printed range on the absolute low, so '25 to 30 bps reduction' is -30..-25, never -25..+30; (11) a `percent`-family measure whose value prints no %, bps, x or 'percent' within 14 characters after it gets the scale note `no_unit: a ratio printed without its %, bps or x` and is served unverified; (12) `FORWARD_CUE_RE` (`forward_number_cue`): a v2 transcript `number` row whose `printed_label` or preceding clause (up to 80 chars after the last `.`, `?`, `;` or ` and `, with no past-actual cue between the forward cue and the value) carries a forward cue converts to `record_type='guidance'` (unless `claim_type` is `third_party`/`hypothetical`, which stays `number`) and gets `forward_number: a stated future figure, served as guidance` so it stays `unverified`, while past-actual statements ("grew by", "we have done", "was ... last year") and cues in an earlier sentence stay plain `number` rows; (13) `industry_figure_cue`: a v2 transcript `number` row whose measure starts with `industry_` / `NEW:industry_` / `NEW:market_`, whose label or clause names a market/industry/macro metric (`INDUSTRY_CLAUSE_RE`, skipping `"our"` / `"market share"`), or that cites a named agency source near the value (`INDUSTRY_SOURCE_RE`) gets `entity_scope='industry'` and `industry_figure: a market/industry figure, not the company's` (`unverified`); (14) `not_management_speaker`: a v2 transcript `number` row whose `speaker` has a non-management role, is moderator/analyst-labelled, or was introduced by the moderator (`_ANALYST_INTRO_RE` / `QUESTION_WE_HAVE_INTRO_RE` on the page or `obs_speaker.build_doc_context` during `--reparse`) gets `not_management: said by a participant, not the company` (`unverified`); (15) `apply_measure_conflicts`: after all page rows are built, v2 `number` rows sharing `(value_text, value, sentence)` keep one row per measure and mark every row in multi-measure groups `unverified` with `measure_conflict: one printed figure mapped to several measures`; (16) `RANGE_TAIL_RE` / `printed_range_high` now allow a scale/percent unit word between the low value and `'to'` (`Rs.1200 Crores to 1300 Crores`, `18 percent to 20 percent`, `5 million to 6 million`) while enforcing unit agreement across both ends; (17) `transcript_bound_kind` (`UPPER_BOUND_TAIL_RE`, `LOWER_BOUND_TAIL_RE_V2`): a v2 transcript `number` row whose label or own preceding clause ends with a bound cue (`more than`, `over`, `at least`, `upwards of`, `in excess of`, `less than`, `below`, `up to`, `at most`, `not more than`, `maximum of`) sets `value_kind='lower_bound'` or `'upper_bound'` and marks it `unverified` in `evaluate_status`; (18) `BY_CHANGE_RE` / `ADDED_CHANGE_RE` + `QUARTER_CHANGE_AFTER_RE`: a v2 transcript level row printed after `increased/decreased by` (allowing trailing approximation/currency words) or `added|net additions of|incremental|addition of` followed by a quarterly period cue (`during/in the quarter`, `this quarter`, `in Q[1-4]`, `sequentially`, `QoQ`) converts to `NEW:<root>_change` with `direction='up'` for additions; (19) `transcript_adjusted_cue` (`TRANSCRIPT_ADJUSTED_RE`): a v2 transcript `number` row whose label or own clause carries an adjusted-basis cue (`excluding`/`exclude`, `ex-<item>` excluding delivery/corporate terms like `ex-factory`, `adjusted`, `pre-Ind AS 116`, `like-for-like`, `on a comparable basis`, `pro forma`) sets `adjusted=1` so `evaluate_status` marks it `unverified`. Tests `reality_engine/tests/test_v2_guards.py`.
- **v2 transcript number guards and `--reparse` (T-241, 24 Nov 2026, Eagle).** Wolf's grade of the first fy27_v2 audit checkpoint (2,000 pages, v2e prompt) failed on numbers: 15 right of 29 (statements 30 of 31). Five script guards now run on every v2 transcript row (`transcript_v2`, or a reply carrying `claim_type`), code only, so the read-gate fingerprint stays `e95108f16e65`: (1) `negative_printed`: 'negative', 'loss of', 'minus', 'net loss' in the label or the 25 characters before the value negates a level row ('EBITDA stood at negative Rs27 crore' -> -27; never a measure named *loss* or a movement already signed); (2) `PERIOD_VALUE_RE`: a value that is a period label ('H1FY28', 'Q2', 'FY27') is dropped, numbers and guidance; (3) `is_cover_letter`: a page 1-2 with 2 of 3 marks (scrip/BSE code/trading symbol/listing department/Regulation 30; 'Sub.:'; 'Dear Sir or Madam') gives no rows at all (T-242: was 3 of 3 exact phrases, so a 'BSE Scrip:' or 'Sub.:' cover passed); (4) a `value_high` below the value is dropped ('20% or 10%'); (5) `printed_range_high`: with no `high_text`, the upper end printed right after the value ('$23 billion to $25 billion', '60% to 65%'; must exceed the low and be under 20x, and both ends share a unit: 'PAT rose by 11% to INR34.5 crores' is a growth and a level, never a range, a false range the first --reparse of 394_v2 caught) fills `value_high`, for guidance from its sentence first. `--reparse --baseline <db with page_reply> --out <copy> --stores ... [--only sel.json]` (`reparse_db`) rebuilds the selected transcript and annual-report pages' rows from the stored raw replies with today's parsing and guards, with no model call and no read gate; v2 guards apply when the reply's `page_reply.fingerprint` names the v2 prompt; `page_read` is updated; an annual-report page is rebuilt with the reader's own inputs (text layer, words, deck as-of/basis, the stored `page_ocr` text) and its statement lines then pass `apply_ar_statement_gate` (T-242, see the annual-report statement gate entry); deck pages are counted, not re-parsed (they also need words/OCR). Pages read before `page_reply` existed (fy27_v2 ckpt_0001) cannot be re-parsed. T-242 (Wolf's grade of the first re-parse, seed 2424: 40/15/2/3 of 60) added four more: (6) `inner_range`: a range printed inside one value_text ('40%-45%', '40-45%', 'INR310 to INR320') sets value and value_high (high must exceed the low, so '2024-25' is no range); (7) a number row whose label is only 'to', 'Rs.', 'INR', 'upto' (`BARE_LABEL`) AND whose value is printed right after a range start ('310 to INR320', `RANGE_START_RE`) repeats the range's upper end and is dropped; (8) `FRACTION_RE`: '1/3' is 33.33 %; (9) a `nim` row whose label or the 60 characters before it say cost of funds / borrowing at (`COST_OF_FUNDS_RE`) becomes `cost_of_funds`. Forward ranges stored as number rows ('will be 18-20%') need the prompt, not a script: left for v2f. Wolf's grade of the second re-parse (seed 31337: 38/15/3/4 of 60; verified rows alone 20/4/0/1) added: (10) `word_fraction`: '14 and a half percent' is 14.5 (also 'and a quarter', 'three quarters'); a range's sign flips as a whole, both from hy4's `sign` field and from guard 1, and guard 5 reads the printed range on the absolute low, so '25 to 30 bps reduction' is -30..-25, never -25..+30; (11) a `percent`-family measure whose value prints no %, bps, x or 'percent' within 14 characters after it gets the scale note `no_unit: a ratio printed without its %, bps or x` and is served unverified; (12) `FORWARD_CUE_RE` (`forward_number_cue`): a v2 transcript `number` row whose `printed_label` or preceding clause (up to 80 chars after the last `.`, `?`, `;` or ` and `, with no past-actual cue between the forward cue and the value) carries a forward cue converts to `record_type='guidance'` (unless `claim_type` is `third_party`/`hypothetical`, which stays `number`) and gets `forward_number: a stated future figure, served as guidance` so it stays `unverified`, while past-actual statements ("grew by", "we have done", "was ... last year") and cues in an earlier sentence stay plain `number` rows; (13) `industry_figure_cue`: a v2 transcript `number` row whose measure starts with `industry_` / `NEW:industry_` / `NEW:market_`, whose label or clause names a market/industry/macro metric (`INDUSTRY_CLAUSE_RE`, skipping `"our"` / `"market share"`), or that cites a named agency source near the value (`INDUSTRY_SOURCE_RE`) gets `entity_scope='industry'` and `industry_figure: a market/industry figure, not the company's` (`unverified`); (14) `not_management_speaker`: a v2 transcript `number` row whose `speaker` has a non-management role, is moderator/analyst-labelled, or was introduced by the moderator (`_ANALYST_INTRO_RE` / `QUESTION_WE_HAVE_INTRO_RE` on the page or `obs_speaker.build_doc_context` during `--reparse`) gets `not_management: said by a participant, not the company` (`unverified`); (15) `apply_measure_conflicts`: after all page rows are built, v2 `number` rows sharing `(value_text, value, sentence)` keep one row per measure and mark every row in multi-measure groups `unverified` with `measure_conflict: one printed figure mapped to several measures`; (16) `RANGE_TAIL_RE` / `printed_range_high` now allow a scale/percent unit word between the low value and `'to'` (`Rs.1200 Crores to 1300 Crores`, `18 percent to 20 percent`, `5 million to 6 million`) while enforcing unit agreement across both ends; (17) `transcript_bound_kind` (`UPPER_BOUND_TAIL_RE`, `LOWER_BOUND_TAIL_RE_V2`): a v2 transcript `number` row whose label or own preceding clause ends with a bound cue (`more than`, `over`, `at least`, `upwards of`, `in excess of`, `less than`, `below`, `up to`, `at most`, `not more than`, `maximum of`) sets `value_kind='lower_bound'` or `'upper_bound'` and marks it `unverified` in `evaluate_status`; (18) `BY_CHANGE_RE` / `ADDED_CHANGE_RE` + `QUARTER_CHANGE_AFTER_RE`: a v2 transcript level row printed after `increased/decreased by` (allowing trailing approximation/currency words) or `added|net additions of|incremental|addition of` followed by a quarterly period cue (`during/in the quarter`, `this quarter`, `in Q[1-4]`, `sequentially`, `QoQ`) converts to `NEW:<root>_change` with `direction='up'` for additions; (19) `transcript_adjusted_cue` (`TRANSCRIPT_ADJUSTED_RE`): a v2 transcript `number` row whose label or own clause carries an adjusted-basis cue (`excluding`/`exclude`, `ex-<item>` excluding delivery/corporate terms like `ex-factory`, `adjusted`, `pre-Ind AS 116`, `like-for-like`, `on a comparable basis`, `pro forma`) sets `adjusted=1` so `evaluate_status` marks it `unverified`. Tests `reality_engine/tests/test_v2_guards.py`.
- **v2 transcript number guards and `--reparse` (T-241, 24 Nov 2026, Eagle).** Wolf's grade of the first fy27_v2 audit checkpoint (2,000 pages, v2e prompt) failed on numbers: 15 right of 29 (statements 30 of 31). Five script guards now run on every v2 transcript row (`transcript_v2`, or a reply carrying `claim_type`), code only, so the read-gate fingerprint stays `e95108f16e65`: (1) `negative_printed`: 'negative', 'loss of', 'minus', 'net loss' in the label or the 25 characters before the value negates a level row ('EBITDA stood at negative Rs27 crore' -> -27; never a measure named *loss* or a movement already signed); (2) `PERIOD_VALUE_RE`: a value that is a period label ('H1FY28', 'Q2', 'FY27') is dropped, numbers and guidance; (3) `is_cover_letter`: a page 1-2 with Scrip/Security Code, 'Sub:' and 'Dear Sir/Madam' gives no rows at all; (4) a `value_high` below the value is dropped ('20% or 10%'); (5) `printed_range_high`: with no `high_text`, the upper end printed right after the value ('$23 billion to $25 billion', '60% to 65%'; must exceed the low and be under 20x, and both ends share a unit: 'PAT rose by 11% to INR34.5 crores' is a growth and a level, never a range, a false range the first --reparse of 394_v2 caught) fills `value_high`, for guidance from its sentence first. `--reparse --baseline <db with page_reply> --out <copy> --stores ... [--only sel.json]` (`reparse_db`) rebuilds the selected transcript and annual-report pages' rows from the stored raw replies with today's parsing and guards, with no model call and no read gate; v2 guards apply when the reply's `page_reply.fingerprint` names the v2 prompt; `page_read` is updated; an annual-report page is rebuilt with the reader's own inputs (text layer, words, deck as-of/basis, the stored `page_ocr` text) and its statement lines then pass `apply_ar_statement_gate` and its verified number rows the T-242 AR row gates (next entry); deck pages are counted, not re-parsed (they also need words/OCR). Pages read before `page_reply` existed (fy27_v2 ckpt_0001) cannot be re-parsed. T-242 (Wolf's grade of the first re-parse, seed 2424: 40/15/2/3 of 60) added four more: (6) `inner_range`: a range printed inside one value_text ('40%-45%', '40-45%', 'INR310 to INR320') sets value and value_high (high must exceed the low, so '2024-25' is no range); (7) a number row whose label is only 'to', 'Rs.', 'INR', 'upto' (`BARE_LABEL`) AND whose value is printed right after a range start ('310 to INR320', `RANGE_START_RE`) repeats the range's upper end and is dropped; (8) `FRACTION_RE`: '1/3' is 33.33 %; (9) a `nim` row whose label or the 60 characters before it say cost of funds / borrowing at (`COST_OF_FUNDS_RE`) becomes `cost_of_funds`. Forward ranges stored as number rows ('will be 18-20%') need the prompt, not a script: left for v2f. Wolf's grade of the second re-parse (seed 31337: 38/15/3/4 of 60; verified rows alone 20/4/0/1) added: (10) `word_fraction`: '14 and a half percent' is 14.5 (also 'and a quarter', 'three quarters'); a range's sign flips as a whole, both from hy4's `sign` field and from guard 1, and guard 5 reads the printed range on the absolute low, so '25 to 30 bps reduction' is -30..-25, never -25..+30; (11) a `percent`-family measure whose value prints no %, bps, x or 'percent' within 14 characters after it gets the scale note `no_unit: a ratio printed without its %, bps or x` and is served unverified; (12) `FORWARD_CUE_RE` (`forward_number_cue`): a v2 transcript `number` row whose `printed_label` or preceding clause (up to 80 chars after the last `.`, `?`, `;` or ` and `, with no past-actual cue between the forward cue and the value) carries a forward cue converts to `record_type='guidance'` (unless `claim_type` is `third_party`/`hypothetical`, which stays `number`) and gets `forward_number: a stated future figure, served as guidance` so it stays `unverified`, while past-actual statements ("grew by", "we have done", "was ... last year") and cues in an earlier sentence stay plain `number` rows; (13) `industry_figure_cue`: a v2 transcript `number` row whose measure starts with `industry_` / `NEW:industry_` / `NEW:market_`, whose label or clause names a market/industry/macro metric (`INDUSTRY_CLAUSE_RE`, skipping `"our"` / `"market share"`), or that cites a named agency source near the value (`INDUSTRY_SOURCE_RE`) gets `entity_scope='industry'` and `industry_figure: a market/industry figure, not the company's` (`unverified`); (14) `not_management_speaker`: a v2 transcript `number` row whose `speaker` has a non-management role, is moderator/analyst-labelled, or was introduced by the moderator (`_ANALYST_INTRO_RE` / `QUESTION_WE_HAVE_INTRO_RE` on the page or `obs_speaker.build_doc_context` during `--reparse`) gets `not_management: said by a participant, not the company` (`unverified`); (15) `apply_measure_conflicts`: after all page rows are built, v2 `number` rows sharing `(value_text, value, sentence)` keep one row per measure and mark every row in multi-measure groups `unverified` with `measure_conflict: one printed figure mapped to several measures`; (16) `RANGE_TAIL_RE` / `printed_range_high` now allow a scale/percent unit word between the low value and `'to'` (`Rs.1200 Crores to 1300 Crores`, `18 percent to 20 percent`, `5 million to 6 million`) while enforcing unit agreement across both ends; (17) `transcript_bound_kind` (`UPPER_BOUND_TAIL_RE`, `LOWER_BOUND_TAIL_RE_V2`): a v2 transcript `number` row whose label or own preceding clause ends with a bound cue (`more than`, `over`, `at least`, `upwards of`, `in excess of`, `less than`, `below`, `up to`, `at most`, `not more than`, `maximum of`) sets `value_kind='lower_bound'` or `'upper_bound'` and marks it `unverified` in `evaluate_status`; (18) `BY_CHANGE_RE` / `ADDED_CHANGE_RE` + `QUARTER_CHANGE_AFTER_RE`: a v2 transcript level row printed after `increased/decreased by` (allowing trailing approximation/currency words) or `added|net additions of|incremental|addition of` followed by a quarterly period cue (`during/in the quarter`, `this quarter`, `in Q[1-4]`, `sequentially`, `QoQ`) converts to `NEW:<root>_change` with `direction='up'` for additions; (19) `transcript_adjusted_cue` (`TRANSCRIPT_ADJUSTED_RE`): a v2 transcript `number` row whose label or own clause carries an adjusted-basis cue (`excluding`/`exclude`, `ex-<item>` excluding delivery/corporate terms like `ex-factory`, `adjusted`, `pre-Ind AS 116`, `like-for-like`, `on a comparable basis`, `pro forma`) sets `adjusted=1` so `evaluate_status` marks it `unverified`. Tests `reality_engine/tests/test_v2_guards.py`.
- **Order filings for the universe (T-242, 24 Nov 2026, Eagle).** Order wins, capex approvals, capacity commissioned and fund raises come from `reality_engine/research/filing_events.py` (T-231), not a new reader: it types a filing by its title and first pages and parses the Reg 30 order table by script, calling hy4 only when the amount is not script-fillable. It read `doc_type='announcement'` only; `EVENT_DOC_TYPES` now also takes `press_release` (4 of 1,188 page-1 press releases in full394 announce an order). Run it on the universe stores with `T228_STORE_ROOT=C:/RealityEngine/tg_build/full394` (26 Nov: unset, it falls back to `measure10`, where the same cNN names are other companies; `main` now prints `store root: ...` first and exits 2 when `--stores` is given without `T228_STORE_ROOT` set or a `--stores` name is missing under the root, test `test_main_names_store_root_and_refuses_missing_store`) (pilot: 20 seeded stores, out `C:/RealityEngine/t242/events_pilot.db`). Test `test_t242_load_docs_reads_press_releases_too`.
- **Order-filing fixes in `reality_engine/research/filing_events.py` (T-242, 24 Nov 2026).** Six script fixes from the 60-row independent grade (`D:/RealityEngine/t242/events_grade/events_grade.csv`, R/P/W/J = 21/23/12/4): (1) Customer parsing (`_annexure_awarders`, `_clean_party`, `order_fields`) prefers the Reg 30 annexure item `Name of the entity ...` (including two-column wrapped labels), cuts body-captured names at ` for `, ` amounting`, ` as per`, ` worth`, ` signif`, and rejects names >80 chars, money tokens (`Rs/INR/₹/worth/crore`), or generic descriptions (`our valued customer`, `a leading`, `customer`, `one of the ...`), storing `NULL` instead; (2) Cancellations and reductions (`_CANCEL_REDUCE_CUE`) retype to `order_amendment` with negative `amount_inr_cr` (with `_locate` print-checking `abs(target)`), while GST/DRC-07/assessment/demand/penalty/show-cause orders are vetoed via `_ORDER_VETO`; (3) `fund_raise` requires an issuance verb (`_RAISE_ISSUANCE`) and vetoes debt-servicing notices (redemption, call/put option, covenant, debenture trust deed, amendment of terms, interest payment) via `_RAISE_DEBT_VETO`, tagging multi-instrument proposals as `mixed`; (4) Results press releases (`_RESULTS_RELEASE`) emit no `order_win`, and quarterly/half-yearly order-inflow roll-ups (`_ORDER_ROLLUP`) are skipped; `capex_approval` and `fund_raise` on results releases (and `capex_approval` when financial results are present) require the amount in the same sentence as `approved`/`awarded`/`sanctioned` and never beside `revenue|EBITDA|PAT|profit|income` (dropping refinancing/delay false positives too); (5) Multi-item filings (`order_rows` reading all 4 loaded pages plus `_ITEM_LOA_AMOUNT` fallback and `_FILING_TOTAL`) emit one row per item (`seq = 1, 2, ...`) with `value_total` set to the printed filing total (`_fold_same_order` skips same-`doc_key` rows and `unique` includes `seq`); (6) Duplicate raise steps (`_raise_stage`, `_assign_raise_ids`) mark DLOF/addendum/EGM-notice filings as `proposed`, cluster `None`/`mixed` equity-family raises under one `raise_id`, and keep only the earliest row per `(symbol, instrument, amount, raise_stage)` as `verified`. Measured with `--no-model` on the 20 pilot stores (`C:/RealityEngine/t242/pilot_stores.txt`, `C:/RealityEngine/t242/fix_runs/events_fix.db` vs script baseline): `309 -> 280` total events (`order_win` `265 -> 245`, `order_amendment` `0 -> 10`, `capex_approval` `4 -> 1`, `capacity_commissioned` `1 -> 1`, `fund_raise` `39 -> 23`), verified `275 -> 262`, `need_model` `27 -> 10`; across the 60 graded rows (2 were model-sourced in `events_pilot.db`), 21/21 R rows kept (only `E07` updated its `raise_id` and `raise_primary` 1->0 when linked to the later QIP allotment), 12/12 W fixed (9 dropped, 3 retyped to negative `order_amendment`), 4/4 J fixed (2 results roll-ups dropped, `E06`/`E11` staged as `proposed` with `E06` demoted to `unverified`), and all 23 P rows addressed. Tests in `reality_engine/tests/test_filing_events.py` (61 passed with `test_no_control_chars.py`).
- **Order-filing round-2 fixes in `reality_engine/research/filing_events.py` (T-242, 24 Nov 2026).** Six script fixes from the 56-row independent grade on 20 new stores (`D:/RealityEngine/t242/events_grade_new20/grades.csv`, R/P/W/J = 31/17/8/0): (1) `capacity_commissioned` (`capacity_fields`, `_COMM_VERB`, `_is_stale_commissioning_clause`, `_pick_capacity_match`, `_plant`) requires a commissioning verb (`commissioned|commenced commercial operations/production|COD|started production|put to use|synchronised|commissioning of`) in the title, subject, or first substantive sentences (after cover-letter `PRESS RELEASE` skip), rejects `foundation stone|bhoomi pujan|groundbreaking|acquisition|acquired` clauses and clauses dated >90 days before `filing_date`, picks the unit capacity from the commissioning sentence itself (skipping host-facility `"at its 15 MMTPA ... Refinery"` and quoted project-name sizes, with explicit `"installed capacity addition"` fallback), adds `MMTPA`/`MWp`/`kWp`/`million pieces`, and normalises `plant` while never returning `'India'`; (2) `fund_raise` (`_raise_size`, `_raise_stage`, `raise_fields`, `_RAISE_OUTBOUND_VETO`, `_NCD_RX`) skips `Market Capitalisation` figures, vetoes outbound investments (`subscribe to` / `invest in` / `acquire stake in`), matches intervening adjectives in NCDs (`_NCD_RX` ranked ahead of `preferential` after stripping SEBI template lines), and classifies `'not exceeding'` board approvals as `raise_stage='approval'` (excluding `"prospectus and allotment of securities"`); (3) `customer` (`_ANNEXURE_AWARDER`, `_ANNEXURE_LABEL_STRIP`, `_FOR_ENTITY_HEAD`, `_clean_party`, `order_fields`) strips `|`, leading `— the`, trailing `Ref...` and row numbers, adds `bank` to `_FOR_ENTITY_HEAD` so `"National Bank for Agriculture..."` stays intact, keeps dotted abbreviations (`B.S.C`), and parses `'Name of the entity awarding the contract : X'`; (4) `order_amendment` (`_order_amendment_clause`, `_amendment_customer`) strips SEBI LODR `'amendments thereof'` boilerplate, gates on an amend/variation/cancel/reduce cue in the title/subject/opening three sentences, and extracts the customer on cancellations/reductions; (5) `capex_approval` (`_CAPEX_REVISED_VIS`) records prior cost and signed delta in `detail` for both `from A to B` and `revised to B vis-a-vis A` revisions, and `model_rows` routes `'annual revenue'` figures into `value_annual`; (6) `main()` reconfigures `sys.stdout`/`sys.stderr` with `errors='replace'` so `₹` in the summary never fails on a `cp1252` console. Measured with `--no-model` (`T228_STORE_ROOT=C:/RealityEngine/tg_build/full394`): on `new_stores.txt` (`C:/RealityEngine/t242/fix_runs/events_new20_fix.db`, `3,519` docs, `194` classified, `need_model` `36`), `177` events (`order_win` `136`, `order_amendment` `4`, `capex_approval` `8`, `capacity_commissioned` `13`, `fund_raise` `16`; `135` verified, `42` unverified, `0` quarantined), keeping `28/28` script R rows (`3` R rows and `1` W row were model-sourced in `events_new20.db`), clearing `7/7` script W rows (`6` dropped, `e77` fixed to `52.83 mw` `Barsingsar`), and recovering all `4` previously missed commissioning filings (`HPCL Chhara 5.0 mmtpa`, `HPCL Visakh RUF 3.55 mmtpa`, `Stove Kraft solar 4.0 mwp`, `Stove Kraft foundry 2.2 mn_pieces`); on `pilot_stores.txt` (`C:/RealityEngine/t242/fix_runs/events_pilot_fix2.db`, `3,680` docs, `303` classified, `need_model` `10`), `282` events (`order_win` `245`, `order_amendment` `10`, `capex_approval` `1`, `capacity_commissioned` `3`, `fund_raise` `23`; `264` verified, `18` unverified, `0` quarantined), keeping `21/21` R rows (`0` lost; `2` J rows were model-sourced). Tests in `reality_engine/tests/test_filing_events.py` (`87` passed with `test_no_control_chars.py` and `test_regress.py`).
- **Order-filing round-3 fixes in `reality_engine/research/filing_events.py` (T-242, 24 Nov 2026).** Seven script fixes from the fresh strict 60-row grade on 20 stores neither round was tuned on (`C:/RealityEngine/t242/events_grade_fresh3/grades.csv`, R/P/W/J = 41/9/9/1; by kind `order_win` 25/5/0/0, `fund_raise` 13/3/5/1, `order_amendment` 0/1/2/0, `capacity_commissioned` 2/0/1/0, `capex_approval` 1/0/1/0): (1) **per-kind gate** `VERIFIED_KINDS = frozenset({"order_win"})`: both status sites (`_assemble_row`'s last branch and `model_rows`' last branch) call `_gate_status`, so a row of any other kind is stored `unverified` with detail `kind_not_gated: <kind> awaits its own 60-row grade` (quarantine and parent-scope branches unchanged); a kind joins the set only after its own fresh strict 60-row pass. Same 20 stores before -> after: `fund_raise` verified 26 -> 0 (36 unverified), `capacity_commissioned` 4 -> 0, `capex_approval` 3 -> 0, `order_amendment` 3 -> 0, `order_win` 192 -> 193 verified; no non-order row is verified. (2) **`fund_raise` agreement veto** (`_RAISE_AGREEMENT_VETO`): credit facility / facility agreement / working-capital loan / supplemental-amendatory-addendum agreement / limit enhanced, reduced or surrendered / sanction letter / warrant forfeiture or lapse / investment or subscription in a subsidiary, JV or associate's shares, none of which is the company's issuance; a title naming the company's own QIP, NCD, preferential or rights issue (`_OWN_ISSUE_TITLE`) is exempt (#16, #19, #21, #43, #45 now gone). (3) **`raise_stage`** (`_ALLOTMENT_DONE`, `_APPROVAL_ONLY`): a board outcome that approves an issue is `approval` even when the annexure prints allotment in a future sense ('allotment of up to', 'date of allotment'); only a completed allotment ('issue and allotment of N shares', 'has allotted', 'allotment of N shares', or a 'post allotment of securities' outcome without an approval phrase) is `allotment` (#29, #46, #56, #60 now approval). (4) **`order_amendment`**: an L-1/lowest-bidder status is vetoed (`_LOWEST_BIDDER`) and a fresh letter of award / new order whose project name says 'loss reduction' is not an amendment, so no order event carries a negative amount (#52 and #58 are now positive `order_win` rows). (5) **`capacity_commissioned`**: a numeric printed date (`01.08.2018` / `2018-08-01`) more than 12 months before the filing date is restated history and vetoes the clause (`_is_stale_commissioning_clause`; a clause dated >90 days before the filing was already rejected) (#6 gone). (6) **`capex_approval`**: a stake acquisition ('acquire ... % stake', 'share purchase agreement', investment in a subsidiary/JV/associate) is vetoed (`_CAPEX_VETO`), so a target's project cost is never the company's capex (#51 gone). (7) **`customer`**: `_ANNEXURE_AWARDER` also reads `Name(s) of the entity awarding the order(s)/contract(s)` with the label and column header between label and value, `_ANNEXURE_LABEL_STRIP` drops a printed `/Contract(s)`, and `_clean_party` cuts an address tail, a `under the administrative control of` clause and a trailing university clause (all six missing customers filled: Jaypee Infratech, UP Jal Nigam (Urban), PGCIL, U.P. Jal Nigam (Rural), MPMMCC/BHU, and the MeitY society on #11); `_FROM_ENTITY` reads the prose form `from <Entity Name> (Limited|Ltd|Nigam|Corporation|Authority|...)`. `_fold_same_order` folds two same-customer order wins within 7 days at 0.5% value tolerance (was 1%), so two adjacent distinct KEC orders (#53) stay two events. Round-3 DBs: `C:/RealityEngine/t242/events_round3.db` (251 events) and `events_round3_new20.db` (176 events; `order_win` verified 103 -> 103); report `C:/RealityEngine/t242/events_round3_report.md`. Tests `test_t242_r3_fix1..7` + the fold counter-test.
- **Order-filing round-4 fixes (T-242, 24 Nov 2026, DeepSeek).** Seven script fixes from a second fresh strict 60-row grade on 25 stores neither earlier round was tuned on (`C:/RealityEngine/t242/events_grade_fresh4/grades.csv`, R/P/W/J = 46/11/2/1 = 5.0% W+J, exactly at the bar). (1) **Customer clean-up** (`_clean_party`): a trailing salutation (`Dear Sir/Madam`, `Respected Sir`) and a trailing city/address after a legal suffix (`Signatureglobal (India) Limited Mumbai` -> `... Limited`) are cut, and `_ANNEXURE_AWARDER` no longer starts a name inside a word (`[^:;]{0,140}?\s*(?P<cust>(?<!\w).+?)`). The **cause of the leading cut** was in `reality_engine/pilot3/order_wins.py` `_OC`: `(?:\s?\(?s\)?)?` after `Order/Contract` consumed the space plus the `S` of the next word (`uth Central Railway`); the plural is now attached or bracketed (`(?:\s*\(\s*s\s*\)|s)?`) and the trailing junk char is punctuation-only (`[^\w\s]?`), so `order(s)`, `orders`, `Order/Contract X` and `order (s) / contract (s)` all end at the value. `_FROM_ENTITY` takes one bracketed token (`GAIL (India) Limited`) and the body-name capture stops at `|`. (2) **`customer_desc`** (new nullable `event` column in `COLUMNS`/`SCHEMA`; `_ensure_event_columns` adds it to an older `--baseline` copy before a scoped merge): a value that is all lower case or starts `a|an|leading|key|domestic|customers|clients|one of|...` is a printed category, not an awarder — `_split_customer` moves it to `customer_desc` and leaves `customer` NULL, on script and model rows (`A hyperscale partner`, `Domestic Telecom Operator`, `Leading telecom infrastructure company`, `key customers in the renewable energy sector`). (3) **Period roll-up veto** (`_ORDER_ROLLUP`): `awarded orders worth X in FY24` and `orders received during the year` are aggregates, not an order (W #51, 900 cr); `order inflow/intake for FY` is read on the **title only** (`_ORDER_INFLOW_TITLE`) because a genuine order-win release (KEC, TRANSRAILL) quotes its own order inflow further down — vetoing the body dropped 10 real rows and was fixed before the final run. (4) **Title aggregate over a split table** (`_FILING_TOTAL` full-rupee branch + `order_fields`): when the title prints the aggregate and the table prints one item of it, the row is the printed aggregate (214.27 cr, not the 115.0194 TPSODL cell, W #38), confirmed against the body's "aggregate order value ... is ₹ 2,14,27,36,930/-". (5) **Cross-filing duplicate** (`_same_customer`): a customer printed once in full and once as its initialism (`TPSODL and TPWODL` vs `TP Southern Odisha Distribution Limited ...`) is the same customer, so the next-day press release (J #44) folds through the existing 7-day 0.5% path into the earlier row's `amend`; a token-subset rule was tried and removed because it folded graded R #7 (`Golden Temple`, 8.9 cr) into a 3.7083 cr row whose `value_annual` is 8.9. (6) Tests: six new cases in `test_filing_events.py` (one per step, from the quoted rows), 85 passed; `test_pilot3_order_wins.py` 7 passed. (7) Measured on the 25 fresh4 stores before -> after: 303 -> 301 events, `order_win` verified 133 (97 script + 36 model) -> 132 (96 + 36), one quarantined SUGSLLOYD row became verified (0.0047 -> 4.68 cr by the same aggregate rule), the two lost rows are W #51 and J #44, all 11 P customer rows are right and **no graded R row changed amount, customer or status**; on the 20 fresh3 stores the round-3 result stands (251 events, `order_win` verified 193, 0 rows lost vs `events_round3.db`).
- **Order-filing round-5 fixes (T-242, 24 Nov 2026, DeepSeek).** Eight script fixes on `fund_raise` from the third fresh strict 60-row grade on 45 stores neither earlier round was tuned on (`C:/RealityEngine/t242/events_grade_fundraise/grades.csv` + `pack.jsonl`, DeepSeek a8f57918: 30 R / 16 P / 10 W / 4 J). `VERIFIED_KINDS` and `order_win` logic untouched (`fund_raise` stays `unverified`). (1) **The step's own amount**: `raise_step_amount(text) -> (amount_cr, how)` (pure; the shared clause reader is `_raise_step_sizes`) stores THIS step's one printed total ("aggregating to Rs X", including an Indian-grouped figure whose currency mark the OCR dropped) or the shares it issued x the issue price — not a sum of angles (QIP 1,140.2161 -> 185.5 cr). (2) **Components are never added** (`_RAISE_COMPONENT` within 90 characters of the printed figure: 25%/75%, the remaining exercise price, an equivalent amount): the 25%/75% warrant receipts are not added (14.57 -> 9.92, 12.25 -> 7.0, 7.0 -> 4.0 cr) and a part conversion is 3,52,941 x 425 = 15.0, not the earlier 500 cr warrant allotment. (3) **Earlier steps and capital are cut at the cue, not summed** (`_RAISE_PRIOR_STEP`: `had allotted`, an earlier/previous issue, `in the FY 2014-15`; `_RAISE_CAPITAL`: paid-up capital before/after the issue, pre/post-issue): 850 -> 500 cr enabling resolution, 1,060.283 -> 1,000 cr QIP. (4) **Vetoes**: `_RAISE_SUBSIDIARY_VETO` (a subsidiary "has allotted" its own rights shares), `_RAISE_ADVISORY_VETO` (an exchange advisory or lock-in letter), and `_RAISE_GENERIC_CUE` without `_RAISE_SECURITY` ("fund raising through debt", nothing named) drop #19, #21 and #43. (5) **Stage map** (`_raise_stage`; `_ALLOTMENT_DONE`, `_RAISE_NOTICE`, `_RAISE_NOTICE_DONE`, `_RAISE_DRAFT_ONLY`, `_RAISE_IN_PRINCIPLE`, `_RAISE_LISTING`, `_RAISE_COMPLETION`): "allotted 300 NCDs" / "considered and approved the allotment of 1,19,99,847 Equity Shares" = `allotment`; a postal-ballot or EGM notice subject line = `proposed` (a board outcome that merely lists the notice among its resolutions approved the issue); "approved the draft Postal Ballot Notice" alone = `proposed`; an exchange in-principle approval = `approval` (not `listing`); `intimation` is gone. 13/13 stage rows right. (6) **Duplicates** (`_fold_same_raise`, called in `build` after `_fold_same_order`): a press release, errata or second letter repeating a step is one event — same company, amount within 0.5% or the same printed share count, within 10 days — and the repeat names the kept row in `amend` (#9, #29, #48, #60); two same-day letters about one step keep the more advanced stage, while a notice and a later stage on a later day are never folded. (7) Tests: six new cases in `test_filing_events.py` (one per step) plus a bundled-instruments counter-test; `test_stage_c_ballot_is_not_an_allotment` now expects `proposed`; 104 passed (86 before). (8) Measured with the round-4 cache (0 new model requests): on the 25 fresh4 stores 301 -> 290 events, `fund_raise` 86 -> 75 rows (all `unverified`), `amend` 27 -> 63, `order_win` verified 132 (96 script + 36 model) unchanged; on the 20 fresh3 stores 251 -> 249 events, `fund_raise` 36 -> 34, `amend` 30 -> 39, `order_win` verified 193 unchanged; across the 60 graded rows 30/30 R unchanged (amount, stage, status), 7/7 amount W fixed, 3/3 not-an-issuance W gone, 4/4 J folded with an `amend` link, 13/13 stage P right. DBs `.tmp/events_r5_fresh4.db` / `.tmp/events_r5_fresh3.db` (worker worktree, not installed): the controller still has to copy them to `C:/RealityEngine/t242/` and repoint `load_observations.EVENTS_PRIORITY` (still the round-4 DBs). Ceiling: a filing that prints only a 75% balance and no percentage keeps the printed balance (graded #22/#41/#45), and a repeat whose amount was read differently stays two rows.
- **Order-filing round-6 fixes (T-242, 25 Nov 2026, DeepSeek).** Three `order_win` causes from a surprise strict audit of 60 **verified** rows on the round-5 DBs (`C:/RealityEngine/t242/audit_orderwin_r5/`, DeepSeek b87f8d84: 52 R / 0 P / 8 W / 0 J = 13% wrong against the 5% bar); no `fund_raise` logic and no `VERIFIED_KINDS` change. (1) **L1-only is not an order yet**: `_AWARD_RECEIVED` (a receive/award verb + LoA/LOI/work order/purchase order/order/contract within 80 characters; round 8 tightens this to the verb beside the noun) and `_l1_only` (title/subject/first 600 characters say lowest bidder / L-1 / L1 status / "emerged as L1" and no award is received; round 8 reads the annexure past 2,600 characters), applied by a new `_finish_scope` at both status sites (`_assemble_row` and `model_rows`): the printed value stays, `status='unverified'` and `why='l1_only'` (detail names the rule; round 8 keeps an L1-only letter out of `order_win` entirely and the stamp stays as the defence for a row that slips through). A received LoA wins even when L1 is also mentioned (audit #26 Kolkata Municipal Corporation, fresh3 #28 KMEW "emerged as the lowest bidder"). 13 fresh3 verified rows unverified, all EMSLIMITED (6.7% of 193); 0 on fresh4. (2) **A subsidiary's order keeps its status and is labelled** (`_subsidiary_name`; `_SUB_AFTER_NAME` for "<Name>, a wholly owned subsidiary of the Company, has received"/"<Name> (wholly owned subsidiary)", `_SUB_BEFORE_NAME` for "our subsidiary <Name>"/"material subsidiary, <Name>"/"subsidiary - <Name>"/"US-based subsidiary <Name>"/"subsidiary of <Parent>, <Name>"; the printed "subsdiary" typo is accepted; candidates are trimmed at verbs/salutations/sentence ends and rejected for articles, qualifier-only or possessive parents, all-caps boilerplate, digits and >3 words without a company suffix): `blank_row` sets `entity_scope='subsidiary'` and `_finish_scope` stores the printed name in `detail` as `subsidiary: <name>` (`detail` is free text, not JSON). A filing that says only "a subsidiary"/"received by subsidiary company" keeps `company` (Wolf, 25 Nov); a third party's subsidiary is the customer, not the issuer's scope (`TenX Realty Limited, (a step-down subsidiary of Raymond Limited)`). 67 fresh4 + 9 fresh3 rows labelled, 0 status/amount moves. (3) **A press-release headline is not a customer**: `_HEADLINE_CUSTOMER` (headline verb or month + day) and `_HEADLINE_PLACE` (all-caps place + date) reject a candidate in `_clean_party`, so "BSNL to Power India's Telecom Future BANGALORE - January 01" is dropped and the existing body-name fallback returns "Bharat Sanchar Nigam Limited (BSNL)". Measured into `.tmp/events_r6_fresh4.db` / `.tmp/events_r6_fresh3.db` (cache copy, 0 new model requests): all 8 W rows fixed as above (#54 folds into the verified 94.3513 cr BSNL row and is linked in `amend`); 52/52 + 46/46 + 41/41 graded R rows unchanged in status and amount (the only non-R change: one EMSLIMITED L-1 P row, `events_grade_fresh3` #23, now `l1_only`); `order_win` verified fresh4 132 -> 132, fresh3 193 -> 179; 107 tests pass. Deliberate ceiling: the scope test is document-level, so an order the issuer received *from* its own subsidiary would also be labelled `subsidiary`.
- **Order-win gate withdrawn (T-242, 25 Nov 2026, Eagle).** `filing_events.VERIFIED_KINDS` is now EMPTY: `order_win` failed its strict grade on 40 untuned stores (fresh5, round 6: 39 R / 5 P / 14 W / 2 J; customers wrong, truncated or garbled, missed subsidiaries, JV gross values, past orders, quarterly roll-ups, repeats). Every event row is `unverified` until a kind passes a fresh-store grade. Event DBs built before this change still carry `verified` order wins: re-run filing_events before any store load. Detail in `docs/research/T-231_filing_events.md` (Gate withdrawn).
- **Order-filing round-7 fixes (T-242, 25 Nov 2026).** Structural `order_win` rules in `reality_engine/research/filing_events.py` for the fresh5 round-6 audit (39 R / 5 P / 14 W / 2 J); `VERIFIED_KINDS` stays empty and `fund_raise` logic is untouched. (1) **Customer**: `order_fields` prefers annexure awarders over `loose_order_v1` title guesses; `_ANNEXURE_AWARDER` stops before `Whether the acquisitions` / `Objects and effects` / `Indicative time period` / `Total cost`, `_ANNEXURE_TARGET_AWARDER` falls back to `Name of the target entity ...`, and `_ANNEXURE_LABEL_STRIP` drops `/Redevelopment(s)`, `/Letter of Intent|Acceptance|Award`, and garbled `con...t(s)` labels; `_strip_party_junk` strips leading/trailing bullets (`•●▪✓✔◦·*`), punctuation and single-letter OCR prefixes, `_clean_party` rejects date, month-year and period strings (`_DATE_OR_PERIOD_CUSTOMER`: `<Month> <YYYY>( to <Month> <YYYY>)?`, `Q1 FY26`, `FY 2025-26`, numeric dates), single generic words (`_SINGLE_GENERIC_CUSTOMERS`), `our`/`its`/`their`/`the Company's` prefixes (`_OWN_PARTY_PREFIX`), bare countries/regions (`_COUNTRIES_AND_REGIONS`), `<Day> <Month>` datelines (`_HEADLINE_CUSTOMER`, `_HEADLINE_PLACE`), and leading table-header words (`_HEADER_PARTY_PREFIX`), while `_BAD_CUSTOMER` narrows `promoter` to `whether the promoter`/`promoter/group` (keeping `Yucca Promoters LLP`). `_split_customer` and `_finish_scope` store `customer = NULL` and append `customer not disclosed` to `detail` on `'Not disclosed'` / `'Confidential'` / `'withheld'` (`_UNDISCLOSED_CUSTOMER`) across script and model rows. (2) **Subsidiary**: `_subsidiary_name` captures quoted names (`_SUB_AFTER_NAME`/`_SUB_BEFORE_NAME`), strips `(formerly known as ...)` before `_SUB_JUNK`, adds `GmbH` to `_SUB_SUFFIX`, extracts multiple comma/`and`-separated names for `subsidiaries` joined by `'; '`, accepts parent-named clauses followed by an active win verb (while still rejecting customer-side third-party subsidiaries), and rejects digits, capacity/unit tokens (`_SUB_UNIT_TOKEN`: `MW`/`MWp`/`DC`/`AC`/..., fixing `'MW DC'`), bare countries, and single-word non-suffix tokens. (3) **Value**: `_consortium_share` matches full-rupee share spans (`_CONSORTIUM_AMOUNT_FULL`) and issuer-gated named shares (`_issuer_tokens`, `_matches_issuer`), storing the company's share and noting the gross value in `detail`; `_strip_past_order_values` removes delivered/executed/earlier/previous order clauses/phrases before value extraction; `_ORDER_ROLLUP` vetoes `orders worth/aggregating to ... in Q2 FY ...` / `in the <Month-Month> quarter`. (4) **Duplicates & builder**: `_fold_same_order` folds a press/media release within 10 days of an order at 0.5% value tolerance when customers do not conflict (treating `Not disclosed`/`Confidential` as unnamed, and never folding a valued press release into an empty prior row); `_finish_scope` stamps `l1_only` and `build()`'s `covered` replaces empty script rows with valid model rows even when `VERIFIED_KINDS` is empty. Measured on copied caches (0 new model requests; `.tmp/events_r7d_fresh{5,4,3}.db`): **21/21 fresh5 W/P/J fixed**; date/period rejection cleared 3 `PREMIERENE` rows, bullet/punctuation stripping cleaned 3 `fresh5` rows + 1 `fresh4` row, and undisclosed handling moved 48 `fresh5` rows (`VEERHEALTH` 30, `QPOWER` 15, `HIGHNESS` 3) to `NULL` + `customer not disclosed` in `detail` (+1 `QPOWER` side-effect); graded R unchanged 25/25 `fresh3`, 51/52 `audit_orderwin_r5` and 45/46 `events_grade_fresh4` (`CAPACITE e8953bba` -> 40% JV share `153.888` cr, computed `unverified`), while on `fresh5` 2 `VEERHEALTH` press releases folded into previous-day Reg 30 filings and the 6 undisclosed-customer R rows moved to `NULL` + `customer not disclosed`; set diffs `fresh4` 11/199 (5.5%) and `fresh3` 3/209 (1.4%), both under the 15% stop bar; 114 tests pass in `test_filing_events.py`. Detail in `docs/research/T-231_filing_events.md` section 3f.
- **Order-filing round-8 fixes (T-242, 25 Nov 2026, DeepSeek).** Structural `order_win` kind vetoes plus the remaining scope/value/customer rules from the gate grade on 40 never-seen stores (`C:/RealityEngine/t242/audit_orderwin_fresh6/`, built with round-6 code: 31 R / 4 P / 23 W / 2 J; rebuilt with round 7, 22 of the 25 W+J failures stood). `VERIFIED_KINDS` stays empty; no rule is keyed on a company name. (1) **Kind gate** (`_not_an_order` used by `classify`, `order_rows` and `order_fields`; `_AUTHORITY_ORDER_STRONG`, `_AUTHORITY_OFFICE`, `_AWARD_NOUN`, `_REGULATOR_APPROVAL`, `_BOARD_OR_APPOINTMENT`, `_AWARD_QUOTED`, `_SELF_SETUP`, `_self_setup_loi`, `_CAPACITY_TOKEN`): the company (or a named subsidiary) must receive/be awarded a contract, LoA, LoI, work or purchase order from a counter-party. Vetoed — an order an authority issues TO the company (tax/compounding/assessment/demand/penalty/refund/remand/warning/acceptance-of-reply beside `order`, or `from the Office of the Commissioner/Inspector/Superintendent` without an award noun, or `SEBI|IRDAI|RBI|tribunal|court ... issued/passed/warned ... order`), a regulator's approval to launch a product, a board-meeting outcome or appointment unless it quotes an award (win verb + order noun + value/`worth`/`from <Name>`), and an LOI/LoA to set up the company's own outlet/dealership/showroom (a capacity project such as a 250 MW solar plant stays an order). `_l1_only` reads the annexure past 600 characters and `_AWARD_RECEIVED` now needs the award verb beside the noun, so the table label "Name of the entity awarding the order(s)" is never an award; an L1-only letter is no longer an `order_win` row. Counter-tests keep a real LoA "received from \<Authority\>", a GST-registered customer and "excluding GST" values. (2) **Scope** (`_SUB_AFTER_NAME` "which is", `_SUB_BEFORE_NAME` "of the Company, M/s"/"i.e.", `M/s` stripping, Latin-1 names, `_SUB_SUFFIX` AB/AS/Oy/SA, `_SUB_LEGAL_LEAD`, `_SUB_STOP`, `_JOINT_RECEIVER`, `_JOINT_SHARE`, `_names_subsidiary`, `blank_row`, `_finish_scope`): named-subsidiary forms print on both sides ("<Name> which is Material Subsidiary of the Company", "Material Subsidiary of the Company, M/s <Name>", "our subsidiary Company M/s. <Name>", "subsidiary Company i.e. <Name>"); a company AND a subsidiary awarded together is `entity_scope='joint'`, and when the filing splits the amounts ("Company ... Rs 300 cr and NPC ... Rs 700 cr respectively") the event is the company's own share with `value_total` the group total; a subsidiary's name is never the customer. (3) **Value** (`_not_order_size`, `_NOT_ORDER_SIZE_BEFORE/NEAR/AFTER`, `_ORDER_SIZE_SENTENCE`, `_FOREIGN_VALUE`, `_foreign_value`): an amount beside a GDV/project-cost/order-book/target/own-investment label is not the order size but must be adjacent (a genuine `Rs 534 crore` next to an "order intake" headline stays; a `Capex/Opex` note after a contract value does not disqualify it), a free-form "approximately INR 400 crore" sentence is readable, and a non-INR/non-USD value stays in `value_text` as printed with a detail note (never converted without a printed rate). (4) **Customer** (`_strip_unbalanced_brackets`, OCR hyphen join in `_strip_party_junk`, "supplied to the \<X\> consortium" in `order_fields`, unspaced hyphens allowed in `_HEADLINE_PLACE`): stray edge brackets are stripped, "Hous- ing" joins to "Housing", "BHEL- TRSL" to "BHEL-TRSL", a `<X> consortium` awarder is read, and a hyphenated company name is no longer a dateline. (5) **Duplicates** (`_fold_same_order`): an unvalued twin cover letter with the same normalised title and date folds into the valued twin, which transfers its amount/value_text to the kept (earlier) row. Measured with copied caches into `.tmp/r8_fresh{6,5,4,3}.db` (worktree `20261125T112919Z-fc9779c7`, 0 new model requests): every fresh6 W+J row fixed (16 gone, 9 in place, #19 carries the #52 USD 3.4 mn and #52 is gone; the 4 P rows also get their printed customer/value text); 193 graded R rows checked across the five sets and none worse (fresh6 #52 folded into #19; fresh4 #40 lost a stray ")"); fresh6 278 -> 257 rows, fresh5 258 -> 256, fresh4 198 -> 197, fresh3 209 -> 200 (4.3%, under the 10% stop); tests 138 passed. Detail `docs/research/T-231_filing_events.md` 3g.
- **Order-filing round-7 fixes (T-242, 25 Nov 2026, DeepSeek).** Structural `fund_raise` rules from a fresh strict 60-row grade on 40 untuned stores (`C:/RealityEngine/t242/events_grade_fundraise_fresh5/`, fresh5: 31 R / 7 P / 22 W / 0 J); no `order_win` logic and no `VERIFIED_KINDS` change (`fund_raise` stays `unverified`). (1) **Issuer rule** (`_RAISE_FOREIGN_ISSUE_VETO`, read on title + first two pages): a subscription to another entity's rights issue, an investment in or acquisition of another company's shares (cash or swap), a subsidiary's/associate's own allotment (also when the security is allotted TO the listed company), a loan granted to a subsidiary, a sale/divestment paid in another company's paper and "right to invest"/"co-invest"/"invested ... in <Name> Limited" are not the listed company's raise. (2) **Step amount** (`_raise_size`, `_raise_count_size`, `_raise_step_sizes`): the printed total of THIS step ("aggregating to", "total aggregating to", "issue size", "for an aggregate consideration of"), else the securities this filing allots/converts x the issue price of the security being allotted or converted. The green shoe inside "up to X including", a premium/base issue/cash or balance consideration/partly-paid tranche (`_RAISE_COMPONENT_BEFORE` reads the prefix), an earlier step ("pertaining to the allotment of", "till date", "after this allotment", "out of the balance"), a fallen-away allottee ("became ineligible") and a 25%/75% balance receipt (`_RAISE_PRIOR_STEP`, `_RAISE_NOT_STEP`, `_RAISE_BALANCE_CLAUSE`) never add — round 7b corrects the last one: a warrant CONVERSION stores the balance the letter prints, see the round-7b entry below. A converted security is priced itself (1,45,010 CCDs x Rs 1,00,000, never the 10,32,09,960 post-split shares x their conversion price; `_raise_instrument`, `_instrument_price`); the subject line's own allotment count wins; a size belongs to the row's instrument (`_raise_family_ok`: a QIP notice never takes an NCD resolution's amount, but a filing approving two instruments still sums them). (3) **Stage** (`_raise_stage`): a board recommendation to seek members' approval (`_RAISE_RECOMMEND`) and an AGM resolution / the AGM's own "for raising of funds" business (`_RAISE_AGM_AGENDA`) are `proposed`; a proposed "issue and allotment of N warrants" item is no longer a completed allotment (`_ALLOTMENT_DONE` now needs "considered and approved the allotment of N"); a press release that says the issue was successfully concluded/closed is `allotment` (`_RAISE_CONCLUDED`). Measured (fresh5 `.tmp/events_r7_fresh5.db`, cache copied, 0 new model requests): all 60 graded rows right (31 R unchanged; 15 W amounts fixed, 7 W vetoed, 6 P stages fixed; #45/#60 gone because the QIP prints no rupee size), verified `order_win` 215 unchanged (195 script + 20 model), fresh4 132 and fresh3 179 (fresh3 rebuilt `model_requests` 0). Tests `test_t242_r7_raise_step_amount_shapes`, `test_t242_r7_not_the_listed_company_as_issuer`, `test_t242_r7_raise_stage_shapes`; 121 passed in `test_filing_events.py`.
- **Order-filing round-7b fixes (T-242, 25 Nov 2026, DeepSeek).** The nine graded R rows round 7 broke on the round-5 grade set (`C:/RealityEngine/t242/events_grade_fundraise/`, stores fresh4/fresh3) are restored with no fresh5 fix lost; no `order_win` logic and no `VERIFIED_KINDS` change (`fund_raise` stays `unverified`). (1) **The company's own priced share issue is the raise** (`_OWN_PRICED_ISSUE`, `_OWN_ISSUE_RAISE`): the foreign-issuer veto is skipped when the clause that produced the size is the listed company's own priced issuance ("issuance of up to 19,99,996 equity shares of the Company ... at a price of Rs. 270 per equity share", or an NCD issue), the outbound veto skips the same shape, and `_RAISE_OTHER_DEAL` no longer vetoes that clause, so a swap paying another company's sellers in the company's own shares (#18, #24, #50) and a board that also approves selling an investment (#3) raise, while an unpriced swap tranche inside a cash raise is still not the step (fresh5 #49). (2) **A conversion stores the balance the letter prints** (`_balance_receipt`, `_balance_unit_price`): "upon receipt of amount aggregating to Rs 40,98,43,332 ... (being remaining 75% of the issue price per warrant)" is the step (#17), else the count x the printed per-unit balance ("Post receipt of balance amount at the rate of Rs. 48.75 per warrant", #22, #41, #45), never a computed 100% from the issue price. (3) **Template cells and page-3 sizes**: a SEBI cell printing "Up to 48,134 Equity Shares of the Company ... at a price of INR 1454.30" without a raise verb is read (#18), and `classify(..., text=...)` sees a size printed past page 2 (#47 KPIGREEN). Measured with the fresh5 cache (0 new model requests): round-5 set 30/30 R unchanged, all nine back at their graded amounts; fresh5 31/31 R unchanged, 22/22 W fixed; `order_win` rows identical to `C:/RealityEngine/t242/orderwin_r7d/events_r7d_fresh{5,4,3}.db` (258/198/209 rows); `fund_raise` rows moved vs round 6 25/75 on fresh4 and 12/34 on fresh3 (over the 25% stop line, reported in `docs/research/T-231_filing_events.md` 3f); 131 tests in `test_filing_events.py`.
- **Model-first `order_win` and `fund_raise` with deterministic script checks (T-242, 26 Nov 2026).** `order_win` and `fund_raise` in `reality_engine/research/filing_events.py` switched from script-only rules to model-first reading via `hy4-flash-free` (`EVENT_PROMPT_V1`, `prompt_fp=546696b94a21` stored in `run_meta`, sending up to `MAX_MODEL_CHARS=20000` across pages 1..4) plus deterministic script verification, while `capex_approval`, `capacity_commissioned`, and `order_amendment` remain script-first. Candidate selection (`_order_win_candidate`, `_fund_raise_candidate`) filters non-raise noise via `_HARD_RAISE_VETO`. `model_rows` checks every extracted amount deterministically (`_parse_printed_amount` via `_find_printed_span`: verbatim substring on pages 0..4, Indian-comma 10x model digit-slip recovery from the actual printed digits, OCR `¥`->`₹` beside `crore`/`lakh`, spaced decimals like `43. 50`, `(In ₹ crore)` table cell headers, while ignoring non-monetary capacity quantities and per-share prices and never summing `board_limit`/`threshold`/`total_issue`; unprinted spans quarantine with `amount_inr_cr=None, amount_usd_mn=None, value_text=None`), validates `entity_scope` (`_awardee_printed`, `_is_listed_company_name` full normalized name match), prefers quantified raises when folding duplicate twins (`_fold_same_raise`), logs non-events (`is_event=false`, `bonus`, `l1_only`, `cancelled`, `withdrawn`) to a new `skip_log` table, and cross-checks model amounts against script parses (`_script_cross_check`, marking mismatches `unverified`). `run_model` honours shared 429 `Retry-After` cooldowns, caches by `(doc_key, prompt_fp)`, and halts if HTTP errors exceed `ERROR_STOP_SHARE=0.05`. `VERIFIED_KINDS` stays empty. Measured into `C:/RealityEngine/t242/model_v1/events_fresh{5,6,7}.db` (`2,362` live `hy4` requests across 120 stores + 2-store smoke test, `0` HTTP errors, `0` unprinted stored `value_text` excl. `_fold_same_order` twin copies): quarantined share `0.52%`/`2.01%`/`2.28%`; `W+J` resolution `16/16` (`orderwin_fresh5`), `24/25` truly fixed (`25/25` non-verified `orderwin_fresh6`), `15/15` (`orderwin_fresh7`), `22/22` (`fundraise_fresh5`), `16/16` (`fundraise_fresh7`); `R` unchanged: `36/39` (`92.3%`, `39/39` w/ `amend` on `orderwin_fresh5`), `26/31` row-level (`83.9%`, `30/31` doc-total sum on `orderwin_fresh6`), `34/35` (`97.1%` on `orderwin_fresh7`), `27/31` (`87.1%` on `fundraise_fresh5`), `24/31` row-level (`77.4%`, `27/31 = 87.1%` w/ `amend` on `fundraise_fresh7`) — `fund_raise` stops below `90%` per set chiefly because `4` `R` warrant/share allotments only print `shares x price` rather than a full rupee total on pages 1..4. Tests in `reality_engine/tests/test_filing_events_model.py` (`26` tests), `test_filing_events.py`, `test_load_observations_gate.py`, `test_regress.py`; detail in `docs/research/T-231_filing_events.md` section 9.
- **Model-first round-2 structural fixes in `reality_engine/research/filing_events.py` (T-242, 26 Nov 2026).** Deterministic script fixes in `model_rows`, `_parse_printed_amount`, `_fold_same_raise`, `_DATE_*`, and `build()` for all `W`/`J` kinds from the `fresh8` grade (`audit_orderwin_fresh8` 53R/1P/6W/0J; `events_grade_fundraise_fresh8` 39R/2P/16W/3J) while keeping `EVENT_PROMPT_V1` (`prompt_fp=546696b94a21`) and `VERIFIED_KINDS=frozenset()` unchanged (`0` new `hy4` requests): (1) Non-cash `fund_raise` vetoes (`_not_a_fund_raise_reason`: share swap / consideration other than cash, Scheme of Amalgamation/Arrangement, ESOP / incentive plan / employee stock option exercise, subsidiary DRHP/IPO or OFS; Page-1 cash check widened to `[:3500]` + `quote` so multi-item outcomes like `KAMATHOTEL` stay); (2) Board-meeting intimations (`_SKIP_STAGES = {"intimation"}`, `_BOARD_INTIMATION_*` guarded against false EGM references via single-line `Sub:` + `_SHAREHOLDER_MEETING_NOTICE_RX`) logged as `skip_log` `stage='intimation'`; (3) `fund_raise` amount parsing & leg assembly (`_parse_printed_amount` strips parenthetical English-word glosses `_PAREN_WORDS_GLOSS_RX` when `>= 100,000` and refuses `> _MAX_EVENT_INR_CR = 100,000.0` cr without breaking `(Rupees ... Crore ...)` on small values; `_merge_same_filing_raises` sums distinct instrument/tranche legs and deduplicates repeated totals; `_fix_issue_price` adds face value + premium; `_fix_printed_shares` recovers printed shares when model drops lakhs/crores zeros; `_in_about_boilerplate` rejects `About <Company>:` amounts; `shares x price_per_share / 1e7` sets `method='computed'`, `value_text=None` with formula inputs in `detail`); (4) `fund_raise` duplicate folding (`_fold_same_raise`: `_same_doc_text`, same-day `Revised` outcome supersedes original, printed `value_text` beats `computed` twin); (5) `order_win` gates (`_not_an_order_win_reason`: capex/plant press releases with background order mention; repeat/continuation disclosures without new value linked via `_DATE_*` `'made on'` + `_ref_date` into `amend`; `_has_plus_band` clears `Cr+`/`$+` band floors to `None`; `_printed_inr_equivalent` stores printed INR equivalents alongside foreign currency). Measured by cached replay (`0` live `hy4` requests, `2,909` cached hits across `fresh5`–`fresh8` into `C:/RealityEngine/t242/model_v2/events_fresh{5,6,7,8}.db`): `0` stored non-`computed` amounts without `value_text`, `0` `computed` rows without formula inputs; `fresh8` `W+J` `6/6` (`order_win`) + `19/19` (`fund_raise`) = `25/25` (`100.0%`) resolved; vs `model_v1`, `243/259` (`93.8%`) graded `R` rows unchanged with `0` unintended regressions (`9` missing amounts populated via Step 3f/5d, `2` multi-leg merges, `4` twin dedups, `1` `$230+M` band floor; `236/259 = 91.1%` vs raw pack baselines). Tests in `reality_engine/tests/test_filing_events_model.py` (+6 tests; `196 passed` across the four filing-events test files). Detail in `docs/research/T-231_filing_events.md` section 10.
- **`order_win` gated again; `fund_raise` fails fresh9 (T-242, 26 Nov 2026, Wolf).** Model-first r2 code (4a3c41b3) on fresh9 = 40 full394 stores no round saw (`C:/RealityEngine/t242/fresh9/events_mf_fresh9.db`, run with `T228_STORE_ROOT=C:/RealityEngine/tg_build/full394`). Hydrogen read-only 60-row grades (brief `tasks/handoff/T-242_events_fresh9_grade_brief.md`): `order_win` 55 R / 3 P / 1 W / 1 J (`C:/RealityEngine/t242/audit_orderwin_fresh9`), Wolf's own check 52 R / 3 W+J (row 47 a BOOT concession revenue stored as an order; row 8 one of two printed orders; row 33 a contract enhancement stored `new_order`) = pass, so `VERIFIED_KINDS = frozenset({"order_win"})` in `reality_engine/research/filing_events.py` (test `test_live_gate_holds_order_win_only_after_its_fresh9_pass`). `fund_raise` 49 R / 5 P / 4 W / 2 J (`C:/RealityEngine/t242/events_grade_fundraise_fresh9`) = fail: double-counted legs (#49, #55), one tranche of two (#37), warrant conversion at 100% price not the 75%/65% balance (#43), amounts printed after page 4 (#5, #9, #25, #52), same-day repeat letters (#17, #48). fresh10/fresh11 (40 + 65 stores) are built and still unseen.
- **`fund_raise` model-first r3 fixes in `reality_engine/research/filing_events.py` (T-242, 26 Nov 2026).** Structural fixes for the four `fresh9` failure modes (`EVENT_PROMPT_V1` `prompt_fp=546696b94a21`, `VERIFIED_KINDS=frozenset({"order_win"})`, and all `order_win` logic untouched; `0` new `hy4` requests on cached replay): (1) **W1 distinct leg deduplication** (`model_rows` `_amt_legs`, `_merge_same_filing_raises`, `_raise_step_sizes` `leg_count`/`distinct_leg`): flattens each event's printed amount legs before merging across same-filing events so a repeated leg span/amount is counted once (`504.04` cr on swap+cash #49, `62.8236` cr on equity+warrant #55), avoids double-counting share counts when `max(shares) * price_per_share` already covers the merged total (`70,742,458` not `71,442,458` on #49 while keeping `2,166,332` on #55), and stops `_raise_step_sizes` from absorbing distinct-count numbered items; (2) **W2 multi-series tranches** (`_SERIES_TRANCHE_TAG`, `_distinct_series_count`, `_raise_split_clauses`, `model_rows`, `_merge_same_filing_raises`): preserves distinct equal-amount `"tranche"` entries up to the filing's distinct `Series N`/`Tranche N` count when consistent with `shares x price_per_share` (`500 + 500 = 1,000` cr on #37); (3) **W3 warrant conversion balance** (`_WARRANT_CONVERSION_CUE`, `_RAISE_BALANCE_MARK`, `_RAISE_BALANCE_UNIT`, `_RAISE_BALANCE_CLAUSE`, `_balance_receipt`, `_balance_unit_price`, `model_rows`): widens balance/receipt matching beyond `25%/75%` to any `%` with `balance subscription amount` and parenthetical words glosses (`Rs. 481 (Rupees Four Hundred and Eighty-One) per warrant (i.e. 65%)` -> `847.5485` cr on #43), keeps r5's `25%/75%` `_RAISE_COMPONENT` rule, and never multiplies `shares x full_price` on a warrant conversion (while keeping rights partly-paid `shares x price`); (4) **P pages beyond 4 & empty openings** (`MAX_RAISE_PAGES = 12`, `MAX_MODEL_CHARS = 45000`, `load_docs`, `_find_printed_span`/`_fix_issue_price`/`_printed_share_counts`/`_is_number_printed`, `_SIZE_CUE`/`_SIZE_RUPEES_GLOSS`/`_RAISE_FULL_AMOUNT`/`_RS_AMOUNT`, `_raise_split_clauses`, `raise_fields`, `model_rows` script fallback): keeps `_text4` for deterministic candidate classification (so `0` cache misses on `fresh9`), extends `doc["pages"]` up to page 12 when pages 1-4 are empty or print no raise size, parses `not exceeding` / `(Rupees ...)` without prefix `Rs.` / `raise funds upto` / OCR `¥` beside `crore`/`lakh`, scopes resolution vetoes before downstream QIB boilerplate, and lets `model_rows` adopt the script-verified amount/page when the model saw no amount (`#5` 100 cr, `#9` 600 cr, `#25` 1500 cr, `#40` 1250 cr, `#52` 100 cr); (5) **J same-day repeats** (`_points_to_letter`, `_VOTING_RESULTS_RX`, `_fold_same_raise`, `unique` stage key): folds unquantified same-day pointer letters (`vide letter <ref>`, #17 -> #46) and same-ballot voting-results/scrutinizer reports (`#48` -> `#12`, updating transitive `amends` chains), keeps distinct same-day `approved_board` + `allotted` steps (`#50` and `#40`) via `{rank, prior_rank} == {3, 5}` and `raise_stage` in `unique`. Tests: `test_t242_r3_fund_raise_script_helpers_and_distinct_same_day_counter` in `reality_engine/tests/test_filing_events.py` and `test_r3_fund_raise_w1_w2_w3_p_j_and_same_day_counters` in `reality_engine/tests/test_filing_events_model.py`.
- **Mix segment guard in `v2/observations.py` (T-241, 24 Nov 2026).** Code-only guard in the number
  path of `build_observations` (no prompt text touched; transcript v2 `read_gate` fingerprint stays `e95108f16e65`):
  after dimension canonicalisation, any number row whose measure matches `MIX_MEASURE_RE` (`revenue.mix`, `mix.share`,
  `volume.mix`, or ending in `_mix` / `_share` excluding `_per_share`; an order-book measure is NOT matched, because a company's total order book needs no part -- Wolf's review caught KPGEL's total order book turned unverified) with
  `segment`, `product`, `geography` and `customer` all empty extracts the named part from `printed_label` via
  `mix_part()` (stripping boilerplate verbs, prepositions, articles and trailing punctuation, and rejecting stop-word-only
  or >6-word results) into `row['segment']` when non-empty; otherwise `mix_without_segment: a share row must name its part`
  is appended to `status_reason` so the row becomes `unverified` (and `apply_parts_sum` does not override it). Measured
  on a copy of `D:/RealityEngine/t241/prompt_ab/ab_v2e.db` (386 number rows): 38 rows match `MIX_MEASURE_RE`, 26 already
  carry a dimension, and of the 12 with all four dims empty, 1 receives `segment` from `mix_part` and 11 get
  `mix_without_segment` (4 turning `unverified` from `verified`, 7 already `unverified`). Tests in
  `reality_engine/tests/test_transcript_prompt_v2.py`: `test_mix_part_extracts_named_parts_and_rejects_empty_labels`,
  `test_mix_guard_sets_segment_from_label_when_dims_empty`, `test_mix_guard_marks_mix_without_segment_unverified`,
  `test_mix_guard_leaves_row_with_customer_or_non_mix_measure_untouched`.
- **Guidance scale in `v2/observations.py` (T-241, 24 Nov 2026).** `guidance_observation` in `reality_engine/v2/observations.py` previously left `_record_row`'s default `scale=1.0` and `unit_family=""` because `build_observations` returns early for `statement`/`guidance` before running the number-row scale block. Both paths now share `_apply_scale` (`printed_scale`, `infer_unit_family`, `money_scale`, `resolve_mt_scale`, `apply_per_unit_scale`), and `evaluate_guidance` pops `_scale_notes`, so guidance rows apply the exact same scale rules as number rows (`Crores` -> `1e7`, `lakh crore` -> `1e12`, `crore liters` -> `1e7` with `unit_family='count'`, `%` -> `1.0`) without touching any prompt template. Tests in `reality_engine/tests/test_observations.py`.
- **T-232: minimal deck stores for the non-91 Telegram companies (21 Nov 2026).** The deck-observation reader
  (`v2/observations.py`, T-230) reads `company`, `doc`, `doc_page` and `routes.csv` beside a store, and nothing
  else; a Telegram-list company the 91-store build does not cover gets exactly that from its investor
  presentations:
  ```
  python -m reality_engine.scripts.tg_measure_build --root D:/RealityEngine/tg_build/decks403 \
      --universe D:/RealityEngine/tg_build/decks403/universe.csv --doc-types deck --parts registry,pages
  ```
  `--parts` names recipe parts in build order (default: all 13, the T-214 recipe unchanged). With `--doc-types
  deck` the run is a deck build: store folders are `dNNN` (the T-214 recipe keeps `cNN`), it reads no T-214
  manifest and writes no T-214 accept copy; the company is resolved by the universe's `isin` column (36 of the
  ticket's 560 `symbol` cells are BSE codes, not symbols), and the per-company manifest is written from
  `deck_figures.deck_sources` for the company's whole ISIN history since 2024-04-01 - "Intimation" letters skipped
  (BSE files "Analyst / Investor Meet - Intimation" under the presentation category), one row per sha256,
  `local_path` re-rooted with `config.resolve_stored_path`. `make_profile` gets `--raw-root D:/RealityEngine/raw`:
  the PDFs stay on Drive and are fetched only into the RawStore cache while read, so a store keeps no PDF.
  `docs_collect --doc-types deck` prefetches no other type (a `concall_audio_link` PDF is read only when
  transcripts are asked for), and the route pass also gets `--doc-types deck`. The measure CSV keeps its T-214
  columns: `raw_ok_files`/`raw_ok_mb` are the decks fetched and `store_mb` the store on disk; the run prints both
  totals and the free space and stops before a company below `--min-free-gb` (default 50).
  Verified against the stores (21 Nov): the ticket's 560 ISINs are all in `master_companies`, 394 have a deck since
  2024-04-01 and 166 have none. `deck_sources` has 3,497 `ok` rows since that date (16.8 GB): 54 are "Intimation"
  letters and 39 repeat another row's sha256 -> 3,404 decks (16.4 GB), 0 held locally and all 3,404 in the Drive
  manifest (`raw_to_drive.db` holds 25,844 rows under `decks/`), so no deck is missing. The build's universe is the
  ticket CSV filtered to those 394 ISINs (an `isin,symbol` CSV; a company with no deck would only build an empty
  store). `deck_sources` stops at 2026-10-25; checked 21 Nov, 291 later "Investor Presentation" BSE filings for 274
  of the 560 companies are not fetched in this ticket (the scout's 273 for 258 had already grown).
  Pilot, 10 companies seeded from the ticket CSV (first ten with a deck: RAILTEL, SOLEX, GPTINFRA, OMPOWER,
  RAJESH, MARINE, VASCONEQ, TRANSRAILL, BRAHMINFRA, CAPACITE), `--parts registry,pages`, run under
  `.tmp/t232/pilot` because the worker sandbox denies D: writes (the controller runs the 394 on D:; the
  `decks403` folder keeps the ticket's name): all 40 recipe
  steps and 10 route steps rc=0, no `ram_stop`, no timeout; 58 decks and 1,838 pages, 294.3 MB fetched and 4.46 MB
  of stores; wall 1,475 s total, median 145 s (max 249 s), peak child RSS 395 MB. Every store opens with
  `company`, `doc` (deck type only) and `doc_page`, and its `routes.csv` has exactly one row per `doc_page` row
  (0 incomplete; 928 `no_figures`, 468 `table_or_chart`, 418 `needs_ocr`, 24 `text_ok`). The T-230 smoke test
  (`python -m reality_engine.v2.observations --stores-root .tmp/t232/pilot --stores d001,d003,d007 --doc-types
  deck --limit 30`) read 30 pages: 760 observations, 2 quarantined (0.3 %), 0 errors, 0 parse failures, 62 label
  proposals, 155 s.
  Sandbox note: this dsh Windows profile runs Python as an identity that cannot write into a Python 3.14
  `mkdtemp` folder (mode 0o700), and the RawStore downloads each company's PDFs into one. The pilot therefore
  ran with `PYTHONPATH` pointing at `.tmp/t232/shim`, whose `sitecustomize` creates the folder `0o777`; run the
  real build on D: outside the workspace sandbox (a normal console) and no shim is needed.
- **T-234: free-model reader bake-off vs hy4 (22 Nov 2026).** The observation reader is selectable:
  `python -m reality_engine.v2.observations --reader <MODELS name>` (default `hy4-flash-free`, unchanged) and
  `--text-only` for a text-only model; the run stats carry input/output tokens and per-call latencies (median,
  p90). Registry entries live in `reality_engine/scripts/extract_deck_figures.py` MODELS: Gemma 4 31B on Google AI
  Studio's OpenAI-compatible endpoint (`GEMINI_API_KEY`, `timeout` 900), Kilo `ling-3.2-flash`, `particle-1`,
  `ernie-5.5-flash-preview`, the already-listed Nemotron VL / Ultra, and `@kilo2` clones on `KILO_API_KEY_2`.
  `reality_engine/scripts/reader_bakeoff.py` (`pages|run|score|report`) reads the 228 golden pages and a 60-page
  annual-report text set with one reader, scores against the golden file (`regress`), hy4 on the same pages
  `(measure, period, value within 0.5%)`, the page text layer and the run's tokens, and writes
  `bakeoff.csv` / `bakeoff.md` plus `disagree_<model>.jsonl`. On 22 Nov the Kilo free tier ran out mid-bake-off:
  Nemotron 3.5 VL read 120/228 pages (golden RIGHT 54/86, accuracy 71/130, 76% hy4 agreement, 20.9 pages/min,
  7,969/8,808 tokens per page), Gemma 1 page (240-300 s/page), and Ling, Particle, ERNIE and Ultra got 429 before
  their first page; the text set did not run. Details in `docs/V2_SCHEMA_CONTRACT.md` section 17.y; artifacts
  `.tmp/t234/`. Round 3 (5 Dec): the Kilo keys are revoked (401) and the Go subscription has lapsed (403), so the
  only live free image route is OpenRouter. Its MODELS entries are `nvidia/nemotron-3.5-super-vl:free@openrouter` and
  `particle-ai/particle-1:free@openrouter` (`OPENROUTER_API_KEY`, `max_tokens` 32000, reasoning off). This account is
  capped at 50 free requests a day (one call per page).
- **T-242: free Go reader bake-off vs hy4 (26 Nov 2026).** All four free OpenCode Go ids read the same 40-page
  sample (seed 1127: 15 transcript, 15 deck `table_or_chart`, 10 results pages from
  `C:/RealityEngine/tg_build/universe_fy27`) with the production reader (`python -m
  reality_engine.v2.observations`, one call per page, same prompt, scratch `--out` DBs only, $0 cost). Pages with
  rows / 40, median and p90 seconds per call: `hy4-flash-free` 37, 9.5, 23.3; `beam-free` 34, 18.2, 29.5;
  `iceman-contributor-free` 35, 129.6, 208.3; `hungerg-free` 19, 94.6, 112.3 (21 of 40 pages came back empty, 18
  of them pages hy4 read, at its 6-request concurrency cap). Verified deck/results numbers that also appear in
  hy4's verified set: beam 79.3% of hy4's, iceman 85.6%, hungerg 38.5%. So no other free Go model replaces hy4 for
  the page read: the image-capable ones are far slower and thinner, and the text-only ones lose every image-only
  or jumbled page. Findings wired into `reality_engine/scripts/extract_deck_figures.py` MODELS: `hungerg-free`
  added with `reasoning_effort: "none"` and `beam-free` set to `"low"` (with reasoning left on both spend the
  16k-token cap thinking and return empty pages; Beam has no `none`). Test
  `reality_engine/tests/test_observations.py::test_hungerg_free_reader_entry`. Results, the sample list and the
  per-model 30-row grade packs (20 verified + 10 unverified, built with `reality_engine.scripts.grade_pack`) go to
  `C:/RealityEngine/t242/go_bakeoff/` -- the worker stages the same tree in its worktree `.tmp/go_bakeoff_deliver/`
  because the sandbox cannot write outside the workspace.
- **T-253: no default page reader; HY4 marked paid (5 Dec 2026, Owner).** HY4 Flash is paid on Go since 3 Dec and no
  free Kilo model has passed the reader test for transcript, results, annual-report or deck pages (Nemotron 3 Ultra
  passed for event filings only: `research.filing_events --reader kilo:nvidia/nemotron-3-ultra-550b-a55b:free`). So
  `reality_engine/v2/observations.py` has no `--reader` default: a reading run without one stops at argument parsing with
  `NO_READER_MESSAGE` (exit 2, before any store or network access); `--reparse` and `--recheck` (no model) need none and
  keep `LEGACY_READER` (`hy4-flash-free`) as the key that existing outputs, `read_gate` fingerprints and old rows'
  provenance were written with. In `reality_engine/scripts/extract_deck_figures.py` MODELS, `hy4-flash-free` and
  `hy4-flash-free@low` carry `"paid": True` and `price` None (Go bills them on the subscription; no per-token price on
  our sheet; cost sums show NaN rather than $0), and `reality_engine/v2/reference_pages.py` `_is_free` refuses any entry
  marked `paid` (so `v2/page_reader.py` and the reference transcriber refuse hy4). Not changed here, still defaulting to
  hy4: `research/driver_claims.py` MODEL, which now needs `--allow-paid-hy4` for extraction (not for `--dry-run` or
  `--judge-only`). `research/filing_events.py` `main` refuses a run without `--reader` unless `--no-model` or
  `--report`; `REALITY_EVENT_READER` still counts as naming one. `v2/observations.py` treats an empty `--reader` as
  missing. Tests: `test_reading_run_without_reader_refuses`, `test_paid_hy4_is_never_free`
  (`reality_engine/tests/test_observations.py`), `test_is_free_refuses_entries_marked_paid`
  (`reality_engine/tests/test_v2_reference_pages.py`).
- **T-234: `beam-contributor` reader entry (4 Dec 2026).** `beam-free` and `hy4-flash-free` left the free Go list;
  Beam Contributor (same model, free in exchange for training on our prompts, Owner's OK 4 Dec) is added to
  `reality_engine/scripts/extract_deck_figures.py` MODELS with beam-free's body (text only, `reasoning_effort`
  low, 16k output). On the same 40-page T-242 sample: 34/40 pages with rows, 577 rows, 43.0% verified, 77.0% of hy4's
  verified deck/results figures (179 of its 192 shared with beam-free's run), 6 parse failures, median 8.5 s, p90 18.7 s
  (`.tmp/go_measure_dec4.py` reads the 26 Nov DBs in place; report
  `D:/RealityEngine/reports/2026-12-04_reader_bakeoff_beam_contributor.html`).
- **T-249: Beam defaults move to `beam-contributor` (4 Dec 2026, Owner).** Every place that defaulted to `beam-free` now
  defaults to `beam-contributor`: `answer/plan_model.py` (MODEL), `pilot3/second_read.py` (MODEL),
  `query/v4/map_vocab_beam.py` (MODEL), `research/driver_claims.py` (JUDGE_MODEL), `scripts/deepseek_heartbeat.py`
  (beam lane), `scripts/dsh_batch.py` / `scripts/run_deepseek_harness.py` (usage; FREE set),
  `scripts/concall_deepseek.py` / `scripts/concall_pilot.py` (free sets), `query/v4/promote_vocab.py` (stop message),
  and the dsh-worker plugin (`plugins/dsh-worker/server/core.py` WORKER_MODELS, `server/plugin_server.py`, README).
  `beam-free` stays accepted for replaying old runs. The free check (`scripts/free_model_check.py`) can no longer
  read Beam from the Zen price table (the row is gone), so `GO_WATCHED` ids are checked against the Go model list's
  own cost block (`go_cost_free`: every price 0 = free; absent from the list = not free) and
  `run_deepseek_harness.free_model_refusal` gates `beam-contributor` on it. `research/driver_claims.py` MODEL is
  still `hy4-flash-free`, which is now paid: extraction needs `--allow-paid-hy4` (T-253). Local readers: an entry whose
  `base` is `http://127.0.0.1` or `http://localhost` gets no key header (`v2/reference_pages.py`,
  `v2/observations.py` `post_once`); `bonsai-2.5-27b` (Bonsai 2.5 27B PQ2_0-mtp + mmproj on the RX 6700 XT, port
  8080, one slot, thinking off) is in the MODELS registry for the 40-page test.
- **T-250: speech to text and Roman Hinglish (4 Dec 2026).** Bake-off of four int8 OpenVINO Whisper models on
  User6's laptop iGPU (`machines/USER6_LAPTOP.md`, report `D:/RealityEngine/reports/2026-12-04_laptop_stt_models.html`,
  scripts/results `D:/RealityEngine/stt_t250/`): turbo for English calls, Trelis whisper-hinglish for Hindi/Hinglish.
  No model writes Roman script, so `reality_engine/processing/roman_hinglish.py` `to_roman(text)` converts Devanagari
  runs to typed-style Roman Hinglish (schwa deletion, a short common-word table, nukta forms, Devanagari digits);
  Latin words and digits pass through unchanged. Tests: `reality_engine/tests/test_roman_hinglish.py`.
- **T-238: the OCR-routed pages (22 Nov 2026).** T-237 found hy4 reading only 56 of SOMANYCERA's 172 deck pages: 72
  pages were routed `needs_ocr` although the store's own `<stem>_ocr.db` already held their words, and Opus read
  2,005 numbers on them from the images; on the 91 set 5,338 deck pages (and 2,853 annual-report pages) sat in
  `needs_ocr`, on decks403 35,311. `v2/page_words.py` (`sibling_ocr_db`) now finds that database beside the store
  with no `--ocr-db`, and `v2/page_route.py` re-routes a page that has OCR words on them with the same rules
  (`table_or_chart` / `no_figures` / `text_ok`), keeping the original reason and naming the OCR pass in
  `word_source` (`ocr_rapid` / `ocr_textrec`); a low dictionary score of the OCR words is not a gate. `v2/
  observations.py` sends the OCR text layout as the page's text layer (plus the image) and runs every check on those
  words, rows carrying `text_source='ocr'`; `--recheck` uses the same text and word boxes; `pages_from_store` also
  takes a `needs_ocr` row whose store holds the page, so an older `routes.csv` is readable. The dead Kilo Dots OCR
  fallback (404) is gone: `T230_OCR_READER` names another reader, else no call. `scripts/tg_measure_build.py` adds
  the on-request part `--parts ocr` (after `pages`, never in the default 13-part recipe), `--ocr-max-seconds`
  (default 540, resumable) and passes the OCR db to the route step:
  ```
  python -m reality_engine.scripts.tg_measure_build --root D:/RealityEngine/tg_build/decks403 \
      --universe D:/RealityEngine/tg_build/decks403/universe.csv --doc-types deck --parts pages,ocr --force
  python -m reality_engine.pilot3.build --profile D:/RealityEngine/tg_build/decks403/d001/d001_profile.json \
      --out D:/RealityEngine/tg_build/decks403/d001/d001.db --part ocr --ocr-max-seconds 3600
  ```
  Measured 22 Nov: c48 deck routes `needs_ocr` 72 -> 0, `table_or_chart` 57 -> 129; the scoped read of 372 pages
  (SOMANYCERA's 72 + 300 random `needs_ocr` deck pages) into a copy of `D:/RealityEngine/t230/obs_91_i.db` gave
  7,524 observations (4,246 verified, 3,274 unverified, 4 quarantined) in 520 s, 7,396 rows `text_source='ocr'`;
  against Opus on the 72 pages 2,002/2,004 values overlap, 1,995 are printed in the OCR words and 1,131/2,002
  matched rows verify; `regress` newly broken 0. RapidOCR on CPU measured 6.47 s/page (20 pages), so 35,311 deck
  pages at 4 processes take ~15.9 h ideal. Details and the measure-code mismatch note: `docs/V2_SCHEMA_CONTRACT.md`
  section 17.w; artifacts `.tmp/t238/`.
- **T-238 stage M: call transcripts and the dictionary-or-NEW measure contract (22 Nov 2026).** `v2/observations.py` reads
  transcripts and refuses silent measure invention. A reply row's measure is a dictionary id or `NEW:<snake_case>`
  WITH `new_definition` and `new_driver_node`; a bare non-dictionary id is kept but `unverified` reason
  `undeclared_new`, a NEW id without its definition/node is unverified, letterhead ids (`postal_code`, `page_number`,
  date ids) are dropped as junk, and `NEW:<id>` brackets are normalised. `measure_new` holds one row per declared id
  (counts, pages, definitions) and `<out>.new_merges.csv` holds model-free merge proposals for review (name tokens +
  definition Jaccard + unit family; nothing applied). `--doc-types transcript` reads every text page of a store's call
  transcripts from `doc_page` (not routes.csv), text-only, through `PROMPT_TRANSCRIPT`, and stores `record_type`
  `statement` (verbatim sentence, speaker, direction) and `guidance` (period, low/high, unit, direction; verifies when
  its value tokens and period words are in the printed sentence) beside the numbers. The measure-choice rule now
  spells out T-237's force-fit traps (segment slice vs total, Total Liabilities incl. equity, pre-exceptional PBT,
  cash-flow change vs stock, combined Loans & Investments, industry growth vs volume, cash profit, JV PBT, PAT to
  owners). DeepSeek V4.1 Flash is the transcript second reader (`--reader deepseek-v4.1-flash --text-only`; MODELS
  entry on the Go base, the Go key in use via `llm_go` (T-253), `reasoning_effort: "none"` is required or its reply is reasoning-only).
  Measured 22 Nov: hy4 240 transcript pages, 4,308 rows (2,190 numbers, 1,969 statements, 149 guidance), 175 s;
  DeepSeek 166 SOMANYCERA pages, 2,174 rows, 233 s; vs Opus's SOMANYCERA read hy4 reproduced 86.9% of his numbers and
  60.3% of his statements, DeepSeek 84.1% / 63.8%; on the 40 graded measure cases the new prompt keeps Opus's graded
  meaning in 28 of 40 (12 exact, 7 declared NEW equal, 9 NEW synonym) against the old 13 exact. Recheck gate on
  `.tmp/t230/obs_91_i.db`: 118 still right, 18 fixed, 0 newly broken. Tests
  `reality_engine/tests/test_observations.py` 138 passed. Details and the 40-case table: `docs/V2_SCHEMA_CONTRACT.md`
  section 17.v; artifacts `.tmp/t238/`.
- **T-238 stage O: statements as whole management passages (23 Nov 2026).** A statement is now one management
  speaker's continuous passage on one topic, verbatim from its first word to its last full stop (2-5 sentences, never
  cut at a PDF line break, page-edge text stops at the last complete sentence, a passage crossing a page sits where it
  starts); management speakers only, and a short answer's question goes in the new `observation.question_context`
  column. Every guidance row and every number row with forward or causal wording also emits its sentence as a
  statement row. Checks: `statement_cut` (no terminal punctuation or ending on and/the/of/to/in) is quarantined,
  a passage naming nothing and carrying no measure is unverified `no_subject`, and a guidance row whose value no
  statement row on its page carries is flagged `guidance_without_statement`. Measured 23 Nov on SOMANYCERA's 166
  transcript pages: sentence recall 92.3% -> **97.4%**, row recall 75.0% -> 95.2%, fragments 33/912 = 3.6%,
  6,709/1,532 tokens per page; `regress observations` on `.tmp/t230/obs_91_i.db` 118 right / 18 fixed / 0 newly
  broken; `test_observations.py` **142 passed**; typecheck clean. Details: `docs/V2_SCHEMA_CONTRACT.md` section
  17.v; scorer `.tmp/t238/score_statements.py`.
- **T-238 stage N: the deck read's coined measures and the page's own period/basis (23 Nov 2026).** `v2/observations.py`
  lifts the verified share of the 394-deck read model-free: `force_fit_veto` rewrites a printed pre-exceptional
  profit to `profit_before_exceptional_items_and_tax` and a cash-flow change in trade receivables/payables to the new
  `changes_in_receivables`/`changes_in_payables` (never the balance); 35 coined ids alias to a dictionary measure
  (guarded: level vs change, percent vs money, share base, entity, stock vs flow, value vs volume, yoy vs from-peak)
  and 29 deck driver measures join the dictionary (305 ids, 180 aliases); `slide_period` dates a row from its page title
  only when the page prints one fiscal label (`period_source='slide_title'`); the deck-as-of rule now covers share count
  and shareholding and stores `period_source='deck_asof'` (the old `deck_period` is renamed by recheck);
  `deck_basis` gives an unlabelled money row the one basis every printed basis word in its deck names
  (`basis_source='deck'`, new column). Scoped recheck of the deck copy: **9,949 upgraded, 0 downgraded, 0 unproven,
  verified 480,459 -> 490,408 (63.1% -> 64.4%), 0 verified rows changed measure**; gate on `.tmp/t230/obs_91_i.db`
  still right 118, fixed 18, newly broken 0. Tests `test_observations.py` 145 passed; alias map
  `.tmp/t238n/stageN_aliases.csv`. Details: `docs/V2_SCHEMA_CONTRACT.md` section 17 stage N.
- **T-238 stage N2: Wolf's hand-read fixes to stage N's period, scope and order rules (23 Nov 2026).**
  `v2/observations.py`: `slide_period` reads only the page's title line (short, label plus title words; no page
  furniture, footnote marker, bare column label or truncated "9M 2025"); `is_stock_measure` is a closed list
  (capacity.*, shareholding_pct, count.shares, plant/outlet/branch/store/location counts), so a deck's as-of date
  never dates customer/country/employee/order counts or ratios; `growth_change_period` gives a growth/change row the
  later label of the page's printed pair; `scope_cue` gives country/industry/customer scope and fills
  `observation.customer` from the printed client, and an order quantity ("697 ... Wagons" under a secured contract)
  becomes the new `order.quantity` id (dictionary 306, aliases 183) instead of `volume.sales`. Recheck of
  `D:/RealityEngine/t230/obs_91_i.db` into `.tmp/t238n2/obs_91_n2.db` (102,074 rows: 500 up, 95 down, 0 unproven;
  scope_cues 290, growth_periods 27, customers_named 171) gates at **still right 118, fixed 18, still wrong 34,
  changed 11, newly broken 0**; `test_observations.py` **157 passed**; typecheck clean. The deck-copy recheck was
  stopped unfinished by the 23 Nov worker stop (`deck_n2.db` not produced; commands in the N2 report). Details:
  `docs/V2_SCHEMA_CONTRACT.md` section 17 stage N2.
- **T-241: transcript speaker attribution post-pass (`v2/obs_speaker.py`, 24 Nov 2026).** Copies `--obs` to `--out`
  via SQLite's backup API, adds `observation.speaker_role`, and for transcript rows (`doc_key` containing
  `concall_transcript` or `transcript`) with empty `speaker`, locates `value_text` (prefixed by `printed_label`
  when both exist, else `printed_label` or `statement[:40]`) in `doc_page.text` from the read-only `cNN/cNN.db`
  stores (mapped 1-based from `--universe`), takes the nearest valid `Name:` turn before that offset (carrying
  the previous page's last turn when none precedes the match, and skipping cover-letter/running headers), and
  classifies `speaker_role` (`management` / `analyst` / `moderator` / `unknown`):
  ```
  python -m reality_engine.v2.obs_speaker --obs <obs.db> --stores-root <full394> --universe <universe394.csv> --out <copy.db>
  ```
  Measured 24 Nov on the 394-company snapshot (`267,614` rows, `2,097` transcripts across `268` stores, `147.02 s`
  into `C:/RealityEngine/t241_speaker/obs394_speaker.db`): transcript `number` rows with a speaker `129,916 /
  136,661` (**95.1%**; `89.2%` of all `145,586` `number` rows); transcript `number` role counts `management`
  `106,991`, `analyst` `20,111`, `moderator` `602`, `unknown` `2,212`, `''` `6,745` (`212,075` / `24,593` / `742` /
  `4,713` / `9,551` across all transcript rows). Hand-check of 30 random transcript `number` rows (seed `241`):
  `28/30` attributed with correct speaker and role, `2/30` left empty (1 cover title before any turn, 1
  timestamp-format transcript without `Name:` colons), `0` wrong speaker, `0` wrong role. Tests:
  `reality_engine/tests/test_obs_speaker.py` (**5 passed**).
- **T-241: canonical measure map and junk quarantine (`v2/obs_measure_map.py`, 24 Nov 2026).** Copies `--obs` to
  `--out` via SQLite's backup API, quarantines deterministic junk `NEW:*` rows (`status='quarantined'`,
  `status_reason += 'junk_measure: <pattern>'` requiring both bare-name regex and value/unit check across
  `year_or_period_label`, `call_or_filing_date`, `page_count`, `identifier_or_reg`, `contact_or_address`, `call_time`,
  `qa_question_count`), normalises names (`NEW:`/`<...>` strip, snake_case, singular/plural, `ratio_of_x_y` word
  order, British/US spelling, curated true-synonym map) to match `measure_dict` / `measure_alias`, and clusters
  remaining `NEW:*` names in `>= 3` companies within matching unit families (fixing `observations.py`'s `rs` plural
  unit-family bug via `effective_unit_family`; `%` vs currency vs days vs capacity never merge), writing
  `measure_map(new_name, canonical, source, rows)`, refreshing `measure_new` via `observations.index_new_measures`,
  and optionally writing `--report <md>`:
  ```
  python -m reality_engine.v2.obs_measure_map --obs <obs.db> --out <copy.db> [--report <report.md>]
  ```
  Measured 24 Nov on the 394-company snapshot (`obs394.db`, `113,864` `NEW:*` rows / `69,148` distinct names,
  `31.89 s` into `C:/RealityEngine/t241_measure/obs394_measures.db`, report `obs394_measures_report.md`): `4,835` junk
  rows quarantined (`year_or_period_label` `1,312`, `call_or_filing_date` `1,078`, `page_count` `1,043`,
  `identifier_or_reg` `766`, `contact_or_address` `379`, `call_time` `193`, `qa_question_count` `64`); `measure_map`
  rows by source `dict` `526`, `alias` `431`, `cluster` `16,125` (`1,294` clusters >=3 companies, `868` multi-member),
  `none` `95,451`; `NEW:*` rows `113,864 -> 112,907`, distinct `NEW:*` names `69,148 -> 67,673` (`65,600`
  non-quarantined). Hand-check (seed `241` against `doc_page` text): `38/40` mapped rows right (`2/40` wrong:
  unquarantined metadata `NEW:conference_call_period` and `NEW:office_number`), `20/20` quarantined junk rows truly
  junk. Tests: `reality_engine/tests/test_obs_measure_map.py` (**3 passed**).

- **T-242: free vision-model OCR fill for the image-only deck pages (`scripts/ocr_fill.py`, 25-26 Nov 2026).**
  Selects every universe store's `routes.csv` row with `doc_type=deck`, `route=needs_ocr` and a reason starting
  `text layer none` (1,363 pages across 136 stores in `C:/RealityEngine/tg_build/universe_fy27`; `--symbols`,
  `--limit`, `--seed` narrow it), resolves the PDF through the store's `doc.source_key` and `raw_store` (Drive-only
  copies are prefetched for the run and deleted), renders a 150 dpi PNG (PyMuPDF), reads it with the bake-off prompt,
  and writes one `ocr_page` row per page whose `method` is the reading model's (`ocr_nemotron_vl` or, from 26 Nov,
  `ocr_deepseek_flash_vl`), `ocr_conf` NULL, `n_boxes` = line count and `words_json` one pseudo-word per line
  `[0, i*12, len(line), i*12+10, line]` (the model returns text, not boxes; `page_words.ocr_words` reads that shape,
  and `page_words.OCR_METHOD_PRIORITY` ranks both fills below `ocr_textrec`/`ocr_rapid`, nemotron ahead of deepseek).
  Rows go to `<out-dir>/<stem>_ocr.db` with `--out-dir` and beside the live store otherwise; `--resume` skips pages
  any ocr_fill model already read, and a page held under another method is never overwritten.
  Free-only: only the ids in `FREE_ROUTES` can be called (`kilo` over HTTP with `KILO_API_KEY` and
  `nvidia/nemotron-3.5-super-vl:free`; `zen` through `opencode run --standalone`, quality order
  `nemotron-3.5-super-vl-free` then `deepseek-v4.1-flash-free`), the paid `mimo`/`hy4-flash` ids are refused by name,
  and a non-zero `step_finish` cost stops the run; keys come from `resource_watchdog.user_env()` and are never
  printed. Model choice per call is the route's model with the lowest EWMA seconds/page (alpha 0.3) among the models
  not cooling down; unmeasured models are tried first in quality order and every 8th call on a route probes its
  least-recently-used model; a throttle cools that model alone (30 s, doubling to 600 s) and requeues the page.
  Concurrency is per route (AIMD): each route starts at `--start-workers` (6) calls in flight, gains one after 20
  successes in a row, loses 30% (floor one) on a throttle and is capped by `--max-workers` (24); threads = the sum of
  the caps, a thread holds a route slot for its call, and every change prints `limit <route> <old>-><new> (<reason>)`.
  The summary JSON adds `models` (per model: `ok`, `err`, `throttled`, `median_s`) and `limits` (final limit per
  route); the page line is `ok   <route>:<short model> <symbol> p<page> <s>s <chars> chars`, and `ocr_fill.jsonl`
  carries `route` and `model`. Two sandbox limits were measured 25 Nov: Zen's HTTP endpoint answers every free model
  with `FreeUsageLimitError` ("Free models work in OpenCode"), and the `opencode` CLI cannot open its log under
  `%USERPROFILE%\.local\share\opencode` inside the dsh sandbox (EPERM), so a sandboxed pilot runs `--routes kilo`;
  outside the sandbox both routes run. Python 3.14's `tempfile.mkdtemp` gives the folder a 0o700 DACL the restricted
  token cannot write into, so `_shared_acl_tempdirs()` creates `raw_store`'s prefetch folders with the parent's
  permissions for the run (a `raw_store` helper would be the general fix). Pilot (25 Nov, 40 pages, seed 1125,
  `--routes kilo`, `.tmp/ocr_pilot`): **40/40 written, 0 errors**, 32 stores, 578.1 s total, 14.5 s/page mean /
  10.7 s median, **6 pages with >= 4 figures**; per-page log `ocr_fill.jsonl`, 10 outputs `samples.txt`. Nothing was
  written beside a live store. Test: `python -m pytest -q reality_engine/tests/test_ocr_fill.py
  reality_engine/tests/test_v2_page_words.py` (**20 passed**: 15 + 5; the brief's `test_page_words.py` is
  `test_v2_page_words.py`). The bulk run waits for the 60-row grade.
- **T-242: OCR slide-type filter (`scripts/ocr_fill.py`, 26 Nov 2026).** Two image grades of hy4 deck rows from OCR'd image-only slides failed on junk from covers/dividers, ads, product photos/packaging/price tags, news clippings and mock-UI screenshots, so OCR rows stay quarantined until filtered. `classify_slide(png, ocr_text)` calls one free vision model at temperature 0 (`FREE_ROUTES`/`model_entry`/`Reader`, paid-id refusal) with the slide image and OCR text for a single JSON kind (`data_table|data_chart|kpi_highlights` -> `data=True`; `text_only|cover_divider|advert_product_photo|news_clipping|mock_ui|other` -> `data=False`); `--classify` classifies pages already in `<out-dir>/<stem>_ocr.db` into `ocr_slide_kind(symbol, doc_key, page, kind, data, model, seconds)` without touching `ocr_page`, and `data_slide_pages(ocr_db)` returns `set[(doc_key, page)]` for `data=1` rows. A free-model bake-off (skill `free-model-bakeoff`) must pick the classifier model before any bulk run.

## Modular store repair (T-218, 16 Nov 2026)

Owner 16 Nov: repair one part of a built store; never rebuild the whole store. `reality_engine/pilot3/part_stamp.py`
writes one `part_stamp` row after every finished part (`part`, `code_hash`, `out_hash`, `inputs`, `built_at`,
`seconds`, `git_head`), and `build.py` stamps the part it ran (`extract` stamps `kpi` and `transcripts`). `code_hash`
covers `PART_FILES`: the part's module, the lexicon and map files it reads, and the helpers that decide its rows. A
shared file is hashed by the functions the part uses (`../gap_loop/prepare.py::store_copies,_read_sqlite`), so a
helper fix marks only the parts that call it; shared plumbing is left out, so a migration does not mark every store
stale. `out_hash` is an order-free hash of `PART_TABLES` (a `table-prefix*` drops the columns a later part writes);
`inputs` records the `out_hash` of each upstream part. `stale()` lists a part as `never stamped`, `code changed`,
`<part> output changed` or `after <part>`.

`reality_engine/scripts/store_repair.py` runs the named part and the parts that read from it, in build order:

```bash
python -m reality_engine.scripts.store_repair --stale --root D:/RealityEngine/tg_build
python -m reality_engine.scripts.store_repair --baseline auto --root <root> [--stores c01]
python -m reality_engine.scripts.store_repair --part guidance --root <root> --stores c01,c02 [--no-dependants] [--note R-003]
python -m reality_engine.scripts.store_repair --part stale --root <root> --stores c01 [--approve-loss]
python -m reality_engine.scripts.store_repair --accept <run id> --root <root> --stores c01
python -m reality_engine.scripts.store_repair note add|set|list ...
```

Owner 17 Nov: every defect is scored and the fixes go in priority order. `note add` refuses a note without
`--kind wrong|corrupt|missed` and `--kind_why` (what the defect does to the data and why), `--companies_hit`,
`--companies_of` and `--hit_basis scan|trial|suspect` (how the companies were counted: a scan of every store's tables,
graded trial answers, or unconfirmed scan hits). `store_repair.scores` gives **severity** = companies hit of companies
counted, **criticality** = wrong 3 (a row or reply served as true is not: the answer is wrong without warning),
corrupt 2 (the source text is damaged, so rows read from it are lost or wrong), missed 1 (absent: the answer says not
found), and **priority** = criticality x (companies hit + trial questions failed). `note tally --graded
<trial>/graded.jsonl --map <trial>/note_map.json` (`{qid: note id}` for every non-right answer; the trial grader
names the note per answer, field `note`) writes `trial_failed` and `trial_companies` on each note and stops on a
failed answer with no note. `note list`, `INDEX.md` and the grid's notes sheet list live notes highest priority first.

- `--baseline <commit|auto>` stamps a store built before stamps existed with that commit's code. `auto` reads the
  store file's modified time, so give the commit when the file was touched since the build.
- `--part` needs `--stores`: one company at a time. A part runs when it is named, when it is stale at its turn, or when
  an earlier part that ran rewrites one of its tables (`part_stamp.rewrites`: `stores` -> `preferred`, `kpi` ->
  `segments`). `--no-dependants` runs the named parts only; `--part stale` re-runs what `--stale` lists.
- Gate: a failed part, or any table with a removed row or a lost served row, puts the store back and keeps the result
  as `repair/<run>/after.db` + `diff.json`, so `--accept <run id>` can put it in place after a hand-read.
  `--approve-loss` skips the row gate.
- `note add|set|list` keeps one entry per defect under `tasks/store_repair/` (`notes.jsonl` plus a generated
  `INDEX.md`); stores are named by build folder, never by company. Every repair and accept appends one line to
  `<root>/repair_log.jsonl`; database copies are kept for the 2 newest runs per store. `store_diff._checkpoint` waits
  up to 120 s and retries when another process holds a read lock, and if a store stays locked `store_repair` restores
  it, records `skipped: database locked` in `repair_log.jsonl`, and continues with the next store.
- Owner 16 Nov: every fix is written up like one notebook cell. A note also carries `--code` (file::function,
  comma list: where the fix lives), `--tables` (the store tables it touches), `--tags` and `--scope general|company`
  (a rule for every company, or a fix that holds for one only). Owner 16 Nov (evening): every patch is written up
  in five points, so a note also takes `--missing` (what the store or code lacked) and `--next` (what can follow).
  `INDEX.md` prints one card per note: 1 why it had to be done (the question), 2 what the problem was (symptom +
  root cause), 3 what was missing, 4 how it was fixed, 5 what can come next; then code, tables, tags, scope, stores
  repaired, runs. The grid's notes sheet and `items` (T-219) carry the two new fields. `note grid --root <root>` writes
  `reports/store_repair_grid.xlsx`: sheet `grid` has one row per store and one column per part (`ok` or
  `stale: <reason>`, plus the notes that repaired that cell), sheet `notes` every field of every note, and sheet
  `completeness` the sign-off counts per store (`store_repair.completeness`, read-only: XBRL and printed result
  quarters since 2024-04, shareholding quarters by source, transcripts, guidance rows, KPI verdicts, order wins,
  decks, annual reports, results documents, latest document and price dates; a missing table is blank, not 0).
  First read, 16 Nov: c09 has XBRL for 7 of 10 quarters; c10 has no XBRL and no shareholding (fetch gaps); c06 has
  11 transcripts and 0 guidance rows (R-001 worded path); c01 has no transcript (no call filed, R-002).
- First use on the ten measured stores in `D:/RealityEngine/tg_build/measure10`, baselined at the commits they were
  built from (c01-c07 `e48b848bd4`, c08-c10 `7616ee321c`): `--stale` listed exactly `profile` (fix C) and `stores`
  (fix A) with their readers. c02 ran `profile` + `stores` + `preferred`, skipped 12 parts and took 45.5 s against the
  263 s median full build, diff empty. The first c02 attempt was REFUSED: `stores` rewrote 450 `fin_quarter_xbrl` rows
  and `preferred` had been skipped, so its windows would have been lost; that is why `rewrites` exists. c01 with all
  15 parts forced: 187.7 s, diff empty (a rebuild is deterministic). c04: 135.2 s, 7 `kpi_series` rows added, 0
  removed. c03, c05, c06: 33-36 s, diff empty. c07: 258.3 s, 74 `shp_category` rows (fix A) and 65 `kpi_series` rows added, 0 removed. c08, c09, c10: 43-53 s, diff empty. All ten stores then read `up to date`.
- **Order wins (T-025, repair note R-003, 16 Nov).** `reality_engine/pilot3/order_wins.py` runs inside the `events` part and writes table `order_win` (schema version 11): one row per order a filing discloses, read from the Regulation 30 table SEBI prescribes by its printed labels (awarder, nature, terms, domestic/international, size, execution period, promoter interest, related party), so it holds for any issuer. Columns: `value_cr` or `value_usd_mn` with `value_text` and `value_source` (`table`, `body`, `title`), `duration_months` with `duration_text`, `seq` (a filing with two orders gives two rows), `title_value_cr` and `title_mismatch` (headline and body disagree), `quote`, `extractor_rule` (`order_table_v1`, `order_text_v1`). A court, tax, tribunal or regulator order is not a row; neither is a results press release; a field that runs into another label (scanned tables) stays empty; a cell with more than one duration gives no `duration_months`; a filing the feed repeats is stored once. Read with `pilot3_sql` (`SELECT announced, awarder, value_cr, duration_months FROM order_win`). Dry run on the ten measured stores (read-only): 19, 18, 2, 3, 1, 17, 10, 2, 1 and 17 rows; 10 rows carry no size. Written so far to store 1 only, through `store_repair --part stale` (2.5 s, 19 rows added, 0 removed); the other stores follow one at a time after a hand-read. Not yet covered: a contract 'executed' or 'extended' with no table and no winning verb in the headline. Tests: `python -m pytest -q reality_engine/tests/test_pilot3_order_wins.py` -> 7 passed.
- **Printed-results scale (repair note R-006, 16 Nov).** `comparatives._unit` now reads a page's unit only where the page declares it (`in lakhs`, `Rs. Crore`); a unit word after a figure is a note sentence. `_roles` tries the declared scale first and lets a scale the XBRL figures confirm beat it. Cause: on store 1, three results filings printed in lakhs had no unit line in the text layer and a note said `Rs. 20 crore`, so 342 `fin_quarter_printed` values on four pages were stored 100 times too large (full-year PAT 1,857.67 crore for 18.58). Those rows were the row checker's reference, so right KPI rows were quarantined as a part of the total. After the repair (`comparatives -> preferred -> ratios -> checks`, 44 s, refused by the gate because the table has no diff key, hand-read, accepted): all 342 values divided by exactly 100, 0 rows lost, 7 gained, `xbrl_ok` 451 -> 566, KPI verdicts quarantined 117 -> 85 and verified 13 -> 20. Unseen ten-company store (copy diff): 0 values changed, 0 rows lost. Stores 2-10: no value changed; on store 10 (no XBRL) the gate refused the first version, which dropped 89 rows of two scanned pages whose unit line reads `Rs on Lakhs` / `Rs. rnlakhs`, so a scan's misread `in` (up to three letters, never a digit) is accepted between the currency and the unit. Pilot stores are not re-run yet.
- **KPI page unit in lakhs (repair note R-005, 16 Nov).** `kpi.page_money_unit` read only billion/million declarations, so a bare table figure on a page printed `Rs. in Lakhs` was stored as crore (store 1: Q4FY24 'revenue 3,117.64 crore' for 31.18, net debt 29,132 crore for 291). It now reads lakh and crore declarations too (`_PAGE_UNITS`; only a declaration, never a unit word after a figure; two different declarations on a page = unsure, nothing changes), and `_page_unit_canon` applies `inr_lakh`. The row checker's `check_page_unit` compared units only, so it also quarantined a row converted correctly; it now passes a row whose stored value is exactly the printed number moved from the declared scale to the row's (`_rescaled_exactly`, 0.01% slack). Store 1 (`--part kpi,checks`, 25.6 s, refused, hand-read, accepted): 57 rows divided by exactly 100, 0 lost, 2 added; quarantined 85 -> 49, verified 20 -> 26, unverified 77 -> 109. The 49 still quarantined are segment revenue, standalone-for-consolidated and period-mapping conflicts the checker is right to stop. Tests: `test_pilot3_kpi.py` 114 passed, `test_row_checks.py` 72 passed.
- **Document map (Owner 17 Nov).** `reality_engine/pilot3/doc_map.yaml` lists, per document type (annual report, results, presentation, call transcript), each section with its heading and row-label patterns, its usual position, the data items, the store table they must land in, the reader that fills it today (`NONE` where none) and a must-exist rule. `python -m reality_engine.pilot3.doc_map scan --root <stores>` labels every held page read-only into `<root>/../doc_map.db` (`page_section`, `section_rows`: rows the section's table holds for the annual report's fiscal year), and `report --out <xlsx>` writes sheets `map`, `gap_summary`, `coverage` and `gaps` (store x section x year printed but empty). First run on the 91 stores (`reports/2026-11-17_doc_map.xlsx`): the cash-flow statement is found in 92% of 270 annual reports, the PP&E note in 96%, the key-ratios note in 93%; printed but no rows: PP&E 239 store-years (85 stores), capital commitments 189 (72), CWIP 175 (64), revenue break-up 170 (60), finance costs 157 (61), segment note 126 (48), cash flow 80 (75), P&L 51, balance sheet 47. Balance sheet and P&L headings are found in only 60-64% of reports: the heading patterns need widening. Tests: `test_doc_map.py`.
- **KPI million spellings (repair note R-017, 17 Nov).** Trial 1 found 51 kpi rows in 10 stores printed in million but stored as crore ("Rs.20000 mns", "INR 1,900+ Mn", "EBITDA (C in Million) 1233.00"); the checker hid 45, but served 6 (order books 10 times too large) because `check_page_unit` skipped any row with a scale word near the number without comparing it. `kpi.VAL_RX` now reads `mns` and a `+` before the scale word, and `page_money_unit` reads "(C in ...)" (the rupee glyph read as a letter). `row_checks.check_page_unit` adds the hard rule `own_scale`: the scale printed at the number (`_own_scale_word`: right after it, or in the label just before it with no number between) must match the row unit unless the value was moved exactly (`_rescaled_exactly`, which now reads only the printed number, so "Rs. 193.76" is no longer read as ".193.76", and ignores a worded sign). Store 4 repaired (order book FY24 20,000 inr_mn = 2,000 crore; FY24 revenue recovered as verified). The re-run over the other 90 stores also applied the R-010 OCR cells to kpi for stores built before it, so 48 runs were refused by the row gate and wait for the R-013 hand-read. Tests: `test_pilot3_kpi.py` 115, `test_row_checks.py` 74 passed.
- **Share count is the parent's (repair note R-008, 16 Nov).** `stores._parent_share_count` drops a consolidated quarterly `share_capital` row (paid-up capital / face value) that is more than 1% from the standalone row of the same quarter end; a consolidated row with no standalone that quarter stays. Cause: SPMLINFRA's Q2FY27 consolidated XBRL filed paid-up capital Rs 13.88 lakh against Rs 17.83 crore standalone, so 694,000 shares were stored for 89.2 million. c07: 1 row removed, nothing else changed. Test: `test_pilot3_shp_drive.py`.
- **Transcript fetch family (repair note R-002, 16 Nov, approved by Owner).** Of 37 queue companies whose store held no call transcript, the BSE feed (to 19 Oct) and the NSE listing (to 16 Nov) show transcripts for 3 (no BSE code, NSE only); 34 have filed none on either exchange since 2024-04, so their stores record no call filed rather than a gap. Steps: `nse_announcements --symbols <file> --out D:/RealityEngine/raw/nse_announcements/<run>` (listing only, 93 companies in 97 s), then `--attachments-only transcript`, which downloads from the stored JSONL only rows whose `record_kind` is `transcript` (600 files, 52 companies, 610 MB, 637 s; the wider `transcript` bucket held 1,673 rows, mostly meet notices and audio links); `docs_collect` already finds `nse_announcements/*/attachments/<SYM>`. `fetch_bse_announcements_daily --start 2026-10-19` refills the market-wide BSE feed, but it writes `analysis/bse_announcements.db`; the stores read `reality_engine/data/bse_announcements.db`, so the new rows are copied across (`INSERT OR IGNORE ... WHERE DissemDT >= <start>`; 16 Nov: 31,155 fetched in about 4 h, 35,336 rows copied, feed now to 2026-11-16 15:38). 34 queue companies filed a call transcript on BSE after 19 Oct (the Q2 FY27 calls); none of the 34 with no transcript did, which confirms them as no call filed. Raw files go to Drive with `raw_to_drive ... hash compare upload`; delete only after the stores are rebuilt. Test: `python -m pytest -q reality_engine/tests/test_nse_announcements.py` -> 29 passed.
- **Full shareholding pattern for any company (repair note R-004, 16 Nov).** `stores.build_shp` read only the local pilot folder `raw/nse_shp_xbrl_pilot`, so a store of any other company held the index's promoter and public lines and no FPI, MF, insurance, holder or pledge row (all ten `tg_build/measure10` stores: 2 categories per quarter, 0 holder, 0 pledge rows). `_shp_parsed` now also looks up every file the profile companies' `shp_index` rows name, by name, in the pilot folder and then `raw/nse_shp_xbrl_universe` (T-209, every filing since 2024-04-01), on disk first, else on Drive through `raw_store` (manifest root `nse_shp_xbrl_universe`; one `prefetch` per build, the temp copy is deleted after parsing). `source_db` names the folder the file came from. A file held nowhere or unreadable is named on stderr and its quarter keeps the index rows; `REALITY_RAW_FETCH=0` keeps the build offline; tests never read the machine's manifest (autouse fixture in `tests/conftest.py`). Copy of c01 (`--part stores` then `preferred`): +369 `shp_category` (10 quarters, 20-56 categories each), +130 `shp_holder`, +10 `shp_pledge`, +20 `share_capital`. The 20 rows `store_diff` lists as removed are the same 20 index rows with `pct_base_shares` and `pct_basis` now filled (pct unchanged), so the repair gate needs `--approve-loss` or `--accept`. Quarters before 2024-04 stay index-only (11 of 21 for c01): the universe fetch starts there. Tests: `python -m pytest -q reality_engine/tests/test_pilot3_shp_drive.py` -> 11 passed (under the dsh sandbox one of them needs a writable `tempfile` dir; the other 10 pass there). T-241 below replaced the whole-folder parse with a name-or-ISIN filter while keeping these rows.
- Tests: `python -m pytest -q reality_engine/tests/test_store_repair.py` -> 13 passed (fixture stores only, a fake
  step runner: stamps, stale reasons, baseline, rewrites, the skip rule, add-only kept, lost row refused and
  accepted, failed part restored, lock, notes).

### One view over every tracked item (T-219, 16 Nov 2026)

Owner 16 Nov: tickets, ideas, rulings and store defects in four shapes become patchwork, and Claude must keep a
persistent memory of the work; trackers stay local, on Drive or in git/GitHub (Issues allowed), never a cloud
service. `reality_engine/scripts/items.py` reads all four sources into one item shape (type, id, status, title,
why, tags, links, source, opened, review_by): `tasks/tickets.jsonl` (written by `task_board`), `tasks/IDEA_BOX.md`,
`tasks/RULINGS.md` (one item per bullet, id `RUL-<section>-<n>`) and `tasks/store_repair/notes.jsonl` (written by
`store_repair note`). Links are the T-/I-/R-/H- ids an item's text names, shown with the linked item's status.
`items render` writes `tasks/ITEMS.md` and `reports/items.xlsx` (generated, never hand-edited); `items due` lists
ideas past their review date and open store defects; `items list [--type] [--open]`. Each source keeps its own
writer and its hooks, so nothing else changed. First render: 45 open tickets, 11 open ideas, 27 rulings, 4 open
defects. `items github [--apply]` mirrors every open ticket and open store defect to the repo's GitHub Issues:
`github_plan` is pure and keys one issue per item by the body marker `<!-- item:<id> -->`: create when missing
(labels `item:ticket` / `item:defect`), edit when the title or body drifted, reopening a closed issue whose item
is still open, close an open issue whose item is done or gone. Ideas and rulings are never mirrored; a dry run
prints the actions, `--apply` runs `gh` with argv lists (both labels first, no token read). Test:
`python -m pytest -q reality_engine/tests/test_items.py` -> 10 passed.

### Question bank (T-217, 16 Nov 2026)

`reality_engine/scripts/tg_questions.py` builds the investor-question bank for the Telegram queue: `harvest` runs one
agy job per company (`gemini-3.8-flash-medium`; each run in its own folder `D:/RealityEngine/tg_build/questions_raw/work/<isin>`, removed afterwards, logs in `tg_build/questions_logs`, because on 16 Nov one run deleted the shared log and fifteen other companies' raw files; only the company name
and exchange symbol are sent), `load` re-reads the raw JSON files and verifies the links, `check` passes a company at
>= 20 stored questions and >= 5 verified found, `export` writes the Excel workbook. The script, not the model, decides
`found` vs `found_unverified`: a `found` question keeps that kind only when its page loads and names the company; a
PDF on the company's own site is taken on its address, and so is an NSE archive file (`nsearchives.nseindia.com/corporate/<SYMBOL>_...`), which NSE names by the filer's symbol (16 Nov: 62 of 191 unverified questions in 4 companies were the companies' own call transcripts there; `load` re-verifies after a harvest); a site whose name (6+ letters) sits inside the symbol or the joined company name also counts (`autoaxle.com` for AUTOAXLES: 18 more). A PDF is first judged on the text layer of its first three pages (`pdf_text`, pypdf), so a BSE attachment named by a random id counts when it prints the company (30 questions, e.g. 'Scrip Name: BHAGERIA ... Transcript'); a scan with no text layer falls back to the address. Still unverified: YouTube links refused with 429 during the check, press and rating-agency PDFs that do not name the company. A `created` question without `grounding_fact` or
`data_needed` is dropped and counted, every second question per kind is frozen by hash (T-172), and `word_overlap` is
stored as a hand-read hint only. Trial on queue positions 1-3: 46/44/47 questions, 441-884 s and 190k-393k tokens per
company, 121/49/78 tool calls; position 3 had only 2 verified found questions because the model gave invalid YouTube
links, so the prompt was tightened. The bank (`questions.db`, the Excel export) lives on D:, and no company list is
written in the repo. Test: `python -m pytest -q reality_engine/tests/test_tg_questions.py` -> 7 passed (injected
fetcher and runner: queue, name tokens, validation, freezing, load/summarise, fenced JSON, one harvest run).

### Randomised question trials over the Telegram stores (16 Nov 2026)

Owner's order (16 Nov): build all 91 queue stores, then trial 1, 2, ... until 90% right, fixing each gap with a
general script. (T-241, 23 Nov: `tg_measure_build --window-start 2026-04-01` builds a this-financial-year-only store; the universe list is every BSE filer since 2026-04-01, `D:/RealityEngine/tg_build/universe_fy27/universe_fy27.csv`.) `reality_engine/scripts/tg_trial.py sample --trial N` draws K questions per built company from
`questions.db` (default 2: one open, one frozen; `found_unverified` excluded; never a question an earlier trial
asked) into `D:/RealityEngine/tg_build/trials/trialN/questions.jsonl` plus `batch_XX.jsonl` (whole companies per
batch, one per answer worker); `--repeat M` also re-asks trial M's open questions to check the fixes. Workers follow
`tasks/handoff/tg_trial_answer_brief.md` (p3ask `--db <store>`, a `gap` field per answer) and write `answers/`;
a separate grader writes `grades/`; `merge` joins them into `graded.jsonl` (answer_run_report input) and prints the
right-rate on frozen and open questions apart. Only the frozen rate is the reported score. Test:
`python -m pytest -q reality_engine/tests/test_tg_trial.py` -> 5 passed.

`tg_trial check --answers --calls --batch [--min-kinds 3] [--prev <first pass>]` lists the qids whose answer
breaks the brief: no answer, no logged p3ask call, `partly`/`not_found` after fewer than `min-kinds` different
tools, or (with `--prev`) a `partly`/`not_found` answer unchanged from an earlier pass. The answer brief makes the
worker run it before finishing. `merge` applies the 9 Nov ruling: a `partly`/`not_held` grade whose root cause is
`question` (the grader's own search confirms no filing states it) counts as right; `grade_strict` keeps the grader's
grade, and both rates are printed; `scope_out` questions are not scored.

Trial 1 (17 Nov, 182 questions): beam-free answerers gave up after one search (30 of 44 in one batch) and, sent
back, logged extra calls while keeping every answer word for word, so answering and grading run on DeepSeek
(`tasks/handoff/tg_trial1/`). Score: frozen 52/87 right (60%; strict 49%), open 54/88 (61%). Non-right causes:
raw_missing 28, question 23, not_extracted 21, reading 12, wrong_row 3, routing 3, compute 2. The fixes are store
repair notes R-014 (calls/decks not held: 27 stores hold neither), R-015 (AR statements and notes not extracted),
R-016 (segment notes and sector KPIs), R-017 (wrong kpi rows: column and Mn/crore), R-018 (9 stores without
shareholding). Report `D:/RealityEngine/reports/2026-11-17_tg_trial1.xlsx`.

## Answer arms, round 13 (T-205, 13 Nov 2026)

Owner's order: the seeded tool run FIRST, then the round-12 pack path answered by the same model, graded blind
together with the earlier sets. Model route: `gemini-4-hydrogen-high` answers and `claude-opus-5-5-medium` grades,
both through the `agy` CLI; DeepSeek builds and smoke-tests only, Claude launches the full runs.

**The two arms.**

* **Arm P (pack), `reality_engine/answer/answer_step.py`.** The round-12 path unchanged: one round-11 reading copy
  per question, ONE model call per question plus at most one repair, the script's calc evaluator, the figure/citation
  check and the first-ten gate. Only the transport changes: `--answer-model agy:gemini-4-hydrogen-high` routes the
  same bytes through `reality_engine/answer/agy_call.py`, and each `answer_<qid>.json` gains `model_tools` and
  `model_data_tool_calls` so the record says whether the model left the pack for the store (it must not: the pack is
  the evidence). `pack_recall.py --plan-model agy:<id>` likewise routes the plan step through `agy_call`; a paid
  direct model is still refused by `plan_model.write_plan`.
* **Arm S (seeded tool run), `reality_engine/answer/seeded_run.py`.** Per question ONE agy Hydrogen run whose prompt
  is the T-199 answer rules rewritten for the `pilot3_*` MCP tools (`pilot3_fact` first for a single number, then
  `fin`/`ratio`/`kpi`/`guidance`/`statements`/`topic`/`cells`/`docs`/`search`/`semantic`/`holding`/`tech`/`sql`, every
  call with `symbol` and `as_of`, arithmetic through `pilot3_calc`, always `as_of`), plus the question, its as_of,
  and the same pack's reading copy labelled "evidence already gathered: start from it, check it, fill what is missing
  with tools". The model answers one JSON object (`answer`, `sources`, `confidence`); the tools in the record come
  from the agy event log, never from the model's claim. `answers.jsonl` is the ds_a shape (qid, question, as_of,
  answer, tools, sources, sql_reason, confidence) with `tool_calls`, `tools_by_name`, `parsed`, `model`, `seconds`,
  `ok`, `error`; `calls.jsonl` holds one line per agy run (attempts, tokens, tool calls by tool, log path).
  Resumable: a qid already in `answers.jsonl` is skipped.

**The agy route (`agy_call.run_agy`).** `agy -p <prompt> --model <id> --mode accept-edits --output-format
stream-json --print-timeout <n>s --disable-slash-commands --dangerously-skip-permissions`, no shell, stdout to the
event log and `CREATE_NO_WINDOW` (MSI rule). The event log is parsed by `agy_call.parse_events` (one parser in the
repo; moved here from the retired agy-worker plugin on 5 Dec 2026). One retry on a transport error (no final
response, the process failed to start); a run that produced a final answer is NEVER retried. Windows caps a command
line at 32,767 characters while a pack reading copy is ~75,000, so a prompt over 24,000 characters is written to
`<cwd>/.tmp/agy_prompts/prompt_<stamp>_<chars>.txt` and the argv carries a one-line pointer that the model reads
first (`read_file`/`view_file`); that read is the only tool call arm P shows. Tests use a fake agy script passed as an
argv list — the real binary is never called in tests.

**The commands Claude runs (full 64 questions).** From the repo root, each run writes its own directory:

```
python -m reality_engine.answer.seeded_run --set bluestar --packs D:/RealityEngine/bluestar/pack_r11 \
    --out .tmp/answers_r13/arm_s --workspace .                      # arm S FIRST (Owner's order)
python -m reality_engine.answer.answer_step --set bluestar --packs D:/RealityEngine/bluestar/pack_r11 \
    --out .tmp/answers_r13/arm_p --answer-model agy:gemini-4-hydrogen-high --workspace .
python -m reality_engine.answer.blind_grade make --set pack=.tmp/answers_r13/arm_p \
    --set seeded=.tmp/answers_r13/arm_s --set ds_a=D:/RealityEngine/bluestar/answers_ds_a \
    --set ds_b=D:/RealityEngine/bluestar/answers_ds_b --out D:/RealityEngine/bluestar/report_r13 \
    --questions D:/RealityEngine/bluestar/answers/questions_in.json --batch 8
python -m reality_engine.answer.blind_grade run  --out D:/RealityEngine/bluestar/report_r13 --workspace .
python -m reality_engine.answer.blind_grade decode --out D:/RealityEngine/bluestar/report_r13
```

`make` shuffles the labels per question with `--seed` (default 20261114), writes `grade_in_<n>.jsonl` (8 questions
each), `GRADING.md` and the key at `<out>/../key_private/key_<out.name>.csv`; the grader is told never to open it.
`run` is one agy `claude-opus-5-5-medium` call per batch and accepts ONE JSON line per (qid, label): `qid`, `label`,
`grade` (`right`/`partly`/`wrong`/`not_held`), `root_cause`, `truth`, `note`; strict parsing, one re-ask when a batch
does not parse, and the missing lines are reported in `grade_run.json` (`unparsed`). `decode` writes `decoded.json`
and `per_question.csv`: per-set totals (`not_held` counts as right, ruling 9 Nov), the per-question table, and
pairwise agreement (`agree_grade` on the strict grade, `agree_right` on right-or-not_held). The grade rules are
GRADING_1.md with the shell's `p3ask` swapped for the same `pilot3_*` MCP tools, because the agy grader has no shell;
`--rules <file>` replaces them.

**Round-13 smoke (13 Nov, BS-001..BS-003, agy runs in the worker).** Arm P: 3/3 answered, 8 figures quoted, 0
data-tool calls, 3 model calls, 204,091 input / 22,898 output tokens, median 52.85 s. Arm S: 3/3 answered, 47 tool
calls, 0 unparsed, 233 s total. One Opus batch: 6/6 grades parsed, both sets 3/3 right, 3/3 agreement. Files under
`.tmp/r13_smoke/`. Stop rule checked before building: agy runs in the sandbox and `pilot3_fact` resolves BLUESTARCO to
`D:\RealityEngine\bluestar\bluestar.db` through the store registry. Tests: `python -m pytest
reality_engine/tests/test_answer_step.py reality_engine/tests/test_plan_model.py reality_engine/tests/test_agy_call.py
reality_engine/tests/test_seeded_run.py reality_engine/tests/test_blind_grade.py -q` (63 passed, 1 skipped).

---

## Answer checker, round 15 (T-213, 14 Nov 2026)

Owner kept run B (the DeepSeek agent with `p3ask`, unlimited calls, whole pages: 54/64) as the
baseline and asked for a code checker around it: no model call inside the checker, no
per-question rule, no evidence pack, and a follow-up text built only from what the code found.
`reality_engine/answer/answer_checker.py` reads one answer set (`answers.jsonl` + `calls.jsonl`,
the T-199 shape) and one store, and reports five checks per answer. A repair agent
(`tasks/handoff/T-213_R15_REPAIR_BRIEF.md`, run by Claude) then rewrites only the flagged lines
and re-runs the checker (max 2 rounds).

**The five checks.** `C1` look-ahead: every cited source and every document named in words
("FY26 annual report", "Q2FY27 call") is known at or before `as_of`; the fact names the late
document and its `known_at`. `C2` calls covered: a question asking how something changed
(change/across/revised/trend **and** calls, management, guidance or commentary) must cite every
transcript whose call falls in the window the question names, or the last four calls; the fact
lists the missing calls by period, `doc_key` and date. `C3` speaker: a sentence attributing
figures to management must have each figure on a cited transcript page under a management
speaker label (role `md`/`mgmt`; `md` is the Managing Director's row, `mgmt` the CFO's, so both
are management); when the figure sits under another label, or a named call is not cited, the
fact names the speaker/page. Hyphenated ranges ("Rs 12-13 crore") are matched as a range, not
as two integers. `C4` scope: a segment question must carry a scope word in the answer, and the
segment's own printed figure for the same metric and date — found in `doc_page` with a 2-gram
match on the question's metric words and the question's date/quarter — must be the value used;
the fact prints the segment figure, its document and page. `C5` dug before "not found": a
not-found/not-stated part needs at least three of search, semantic, topic, cells and statements,
one `page` read, and four distinct lookup tools in `calls.jsonl`.

**CLI and output.**
```
python -m reality_engine.answer.answer_checker --db <store> --answers <folder> --out <file.jsonl> [--qid BS-031 ...]
```
One output line per answer: `{"qid", "checks": [{"id", "ok", "fact"}], "followup"}`, where
`followup` is empty or `Check failed: C3 - <fact>. Look again in <doc list>.` for each failed
check. The checker never opens the grades; grades are used only to measure it.

**Measured on run B (14 Nov, `answers_ds_b`, `.tmp/r15/check_ds_b.jsonl`).** 64 answers,
15 flagged. Of the 10 graded misses (1 wrong, 9 partly) it flags 9: BS-008 and BS-040 (C4, the
company-wide 7,229.22 cr order book used for the segment's 5,141.78 cr), BS-018 (C3, the
analyst's Rs 12-13 cr given to management), BS-027 and BS-034 (C3, figures under a non-management
speaker or a named call not cited), BS-026 and BS-051 (C5, not-found after three routes),
BS-031 (C1, the FY26 annual report at an as_of of 2024-11-30) and BS-036 (C2, one of six calls
cited). It does not flag BS-025 (prose wording the checks cannot see). It flags 6 of the 54
non-miss answers — the three `not_held` answers (BS-009, BS-055, BS-059, which did stop early)
and three right answers whose management figure sat off the cited page (BS-016, BS-017,
BS-019); the target was >=8 of 10 misses and <=8 false alarms.

**Tests.** `python -m pytest reality_engine/tests/test_answer_checker.py -q` (10 tests, 10
passed): a tmp store built from a few real Blue Star rows, one failing-then-passing test per
check on the run-B cases (BS-031, BS-034, BS-018, BS-008, BS-026), a check that a
figure-change-between-quarters question is not a calls question, and a CLI test. The tests build
their case directory under `.tmp/answer_checker_tests/` because pytest's own `tmp_path` cannot
scandir under the Windows sandbox; `--basetemp` is not needed.

---

## Evidence pack (T-205)

Two planners live in `reality_engine/answer/`. `--planner script` is the round-3 word-matching plan. `--planner model` builds a per-company menu (`menu.build`, read-only, `menu.render` under 8,000 chars: financial lines by table with annual-only cash-flow/balance-sheet lines, KPI/ratio names with period ranges, guidance metrics with call dates, holding categories and quarter ends, the price range and `price_rows`, calls and decks by doc key/date/pages, other doc types as counts) and asks ONE free Beam call (`beam-free`, `--plan-model`) for the question's `parts` and at most 25 `{part, route, args}`; `plan_model.validate` checks every route (`routes.yaml` `plan_routes`), argument and menu name, one repair call fixes what it can, rejected entries go to `route_errors`, and invalid JSON after the repair falls back to the script planner (`planner: "script_fallback"`). `gather(..., lookups=, parts=)` is a UNION: the round-3 script routes run at full quota AND the plan lookups run, each with its own per-route quota; a planned lookup that returns nothing is retried by script (without its period, then each significant word of `terms`/`query` alone, logged under the lookup's `retries`); every planned `fin`/`fact` metric+period also fetches the printed `cells` for it (`derived`); every `search`/`statements` hit in a call or deck reads the full page of its top 3 hits (`derived`); `lookups_extra.price_rows` serves price sessions with the previous session's close, adjusted close and a first-to-last adjusted return (prior close, multi-year return; a range over 80 sessions returns its two endpoints and the return row, never 1,500 sessions), and holding lookups add the filed share count at each quarter end asked. Coverage is per part with an explicit all/some/none `status`, each lookup's items, retries and derived lookups; a lookup or retry with 0 items prints `not found` and counts as not found. The pack keeps plan-lookup items first. The reading copy (`pack_<qid>.txt`, the scored and answered text) is the round-6 rendering with a **150,000-character cap**: a typed row prints its lead line plus the row content (the `quote` and every numeric field), page/statement text prints whole, an identical item prints once, and the only trimming is a row's provenance blob, absolute paths and null/empty fields. Over 150k only script page/rest items are dropped from the lowest rank up (logged in `reading_cut`); typed rows and plan items are never dropped. Compaction to 60,000 characters was tried in rounds 7-8 and lost evidence (reading-copy hit/partial/miss 34/20/10 and 27/31/11 in round 6 -> 27/26/11 and 26/30/13 in round 8): do not repeat it. The score is the reading copy's bytes (`hit`), with `hit_json` and `hit_rounded` beside it; `hit_clean` was removed because it misclassified real figures. `pack_recall._strip_noise` ignores an item's lead label, so the label is not evidence: rescored with that rule the round-9 and the round-11 copies both score 36/20/8 (Blue Star) and 30/29/10 (Aurobindo); the older 37 included BS-017's truth number 116 matching the positional label `[116]`, which the copy's text does not carry. Kept: `event_doc` price rows, 0 items = NOT FOUND, every part needs a lookup, and the shared `lookups_tech.day0_for` rule. Each question writes `pack_<qid>.json`, `pack_<qid>.txt` and `plan_<qid>.json` (validated plan + raw replies); plans cache in `.tmp/plan_cache/` by (question, as_of, menu text, model, rules version). Run: `python -m reality_engine.answer.pack_recall --set bluestar --workspace . --planner model --out .tmp/pack_r11/bluestar` (or `aurobindo`; summary in `summary.json`, `--limit N` for a smoke run). The semantic route needs `REALITY_DATA_ALLOW_PAID_EMBED=1`. Tests: `python -m pytest reality_engine/tests/test_evidence_pack.py reality_engine/tests/test_plan_model.py -q --basetemp=.tmp/pt1` (the model call is mocked; the round-5 tests cover the union, retries, cells-for-fin and price_rows).

## Answer step (T-205 round 11)

`python -m reality_engine.answer.answer_step --set bluestar --packs .tmp/pack_r11/bluestar --out .tmp/answers_r11/bluestar --answer-model deepseek-v4.1-flash --retry-unparseable --reuse .tmp/answers_r10/bluestar --reuse-packs .tmp/pack_r9/bluestar` reads one round-11 reading copy per question and makes ONE model call (stable Go session id). The default is the approved paid `deepseek-v4.1-flash` (Owner, 13 Nov, while Beam is rate limited); `beam-free` is still selectable. A 429 waits 30, 60, 120 then 240 seconds; a question still limited is written with `status: "rate_limited"`, a finished answer is skipped on resume, `--retry-unparseable` re-asks the unparseable ones, and `--reuse DIR` reuses a round-10 saved reply that passes the new check offline (`--reuse-packs`, default `.tmp/pack_r9/<set>`, supplies the old copy's printed order for its positional ids), so a fixed check need not re-buy the answers. Files: `reality_engine/answer/answer_step.py` (this section), `reality_engine/answer/evidence_pack.py` (`_reading_block` prints the id, `reading_order` exposes the printed order) and `reality_engine/answer/pack_recall.py` (`_strip_noise` ignores the lead label).

Round 10's defect: the reading copy printed a position (`[1] fin ...`) while the check wanted the pack id (`fin-3`); the model copied `fin-1`, `12` or `[21]`, so 108 of 119 Blue Star figures cited an id the copy never printed, and the offline re-check recovered 96 of them by mapping the old positions. The round-11 copy prints each item's pack id as the only label (`[fin-3] doc=... p...`); `check_answer()` resolves exactly that id, tolerant of brackets, case and surrounding spaces, and nothing else. A figure's quote must appear in its cited item after whitespace/line-break normalisation; a quote that still differs falls back to the value appearing in that item's text (unit and printed-rounded forms allowed; a bare 4-digit integer in the item is matched even though it is a year elsewhere), kept as `verified_value_only` and flagged, never removed; a value that is not in the cited item is still removed. Dates (30 September 2026, 31.03.2026), fiscal-period labels (Q2FY27, H1, FY2025-26, 52-week), page references (p. 9), ordinals and labelled references (1st, Segment 1, Table 2, Tier-3), years and counts restating the question are not figures, so they are neither checked nor scrubbed; everything else is.

The model never computes: `compute()` evaluates each calc expression with an AST arithmetic-only evaluator, fills `{{name}}` placeholders and keeps the formula with its inputs beside the answer. Round 10 also dropped the calcs the model wrote INSIDE a part (the JSON skeleton has `calcs` per part) because the normaliser read only a top-level key: 16 Blue Star answers kept raw `{{...}}` text. `_normalise` now collects per-part calcs, remaps the part-relative input indices onto the flattened figures list, and a calc whose input figure did not pass the citation check fails (`did not pass the check`), so a removed figure cannot leak back through a computation; a placeholder with no calculation becomes `[unverified]` and is listed. Every number of the final answer must be a checked figure or a computed result. Failures go back in ONE repair call, and whatever still fails is removed and listed under `unverified` — never silently kept. Empty or length-cut replies are retried once; `MAX_TOKENS` is 8,000 (the longest valid round-10 reply was 2,034 output tokens). The runner's first-ten gate stops a run when more than 20% of cited figures were removed, printing the reasons. A part is `not_found` only with coverage status none or it states what it read (`abstained_with_evidence`).

`--recheck` re-runs compute + check on the saved `raw_replies` with no model call (old positional ids map through the old reading copy's printed order; figures whose id cannot be mapped are reported and counted as removed): round 10 Blue Star 96 of 119 figures were saved by the id fix, 42 of 52 parseable answers had nothing removed (90 verified, 7 `verified_value_only`, 22 removed: 16 quote+value, 5 unmapped id, 1 value); Aurobindo 88 of 130 and 50 of 66 (92 / 10 / 28: 11 quote+value, 14 unmapped id, 3 value). `--refill` replays the same replies and rewrites the answers (calcs, placeholders, scrub) with no model call. Round-11 Blue Star result: 64/64 answers, 0 unparseable, 199 figures cited, 165 quote-verified, 34 `verified_value_only`, 0 removed, 64 answers with nothing removed, 98 parts answered / 17 not_found / 9 abstained, 27 calcs, 35 answers reused; 39 model calls (including the first-ten gate run), 1,355,853 input and 153,423 output tokens, 901.2 s of model time (max 84.6 s). Answers cache in `.tmp/answer_cache/` by (reading-copy hash, model, prompt version); each question writes `answer_<qid>.json` plus one `answers.csv`/`summary.json`, and `recheck.json`/`refill.json` beside them. Tests (model mocked): `python -m pytest reality_engine/tests/test_answer_step.py reality_engine/tests/test_evidence_pack.py reality_engine/tests/test_plan_model.py -q --basetemp=.tmp/pt1` (50 passed). Round 12 formats figure and result tokens in the text by script (integers without `.0`, thousands separators, rupee amounts of one crore or more as crore at two decimals, percentages at two decimals with no space before `%`, a percentage difference labelled `percentage points` once), names the calc, the unresolved input and the figures that do exist in the repair, and after repair replaces only that result with `not computed (input missing: <name>)` while flagging the part; six answers were re-asked and the rest refilled offline into `.tmp/answers_r12/bluestar` (200 figures cited: 165 quoted, 35 `verified_value_only`, 0 removed; 29 calcs; round-12 cost 9 model calls, 269,098 input and 27,562 output tokens) — 52 tests pass.
- **Quota pacing (`scripts/quota_pace.py`, T-242, Owner 24 Nov 2026).** Owner: a full 5-hour window costs ~8-9% of
  the weekly quota, so unspent windows waste the weekly reset. `python -m reality_engine.scripts.quota_pace` prints,
  per account in `ops_rules.json` "quota": windows left to the deadline (rest of the current one plus every 5 h after
  its reset), the most a full spend of each reaches, and the share of EVERY window to spend
  (`(target - weekly) / (k * windows)`), with what the current window should show by now. `k` (weekly points per full
  window) starts at 8.5 and is learned from `.tmp/quota_samples.jsonl` (weekly growth / 5-hour growth inside one
  window). The ops gate flags an account whose 5-hour use is >10 points behind that pace.
- **Deck guards (T-242, 24 Nov 2026, Wolf; deck pilot grade `D:/RealityEngine/t242/deck_grade/deck_grade.md`: verified
  31/7/2/3 of 43).** `build_observations(deck_guards=True)` (set for doc_type deck): a growth/change measure printed
  after a decrease word in its own clause (`DECREASE_RE`: decreased, declined, de-growth, negative growth, fell, lower by...) is negative
  ("EBITDA decreased 79%" was +79); a page-1/2 filing cover letter gives no rows. On deck and v2 transcript rows a NEW:
  measure with no unit is `no_unit` (unverified): "Regulation 30", "since 2021" and unlabelled Rs Cr tables
  were verified. (Printed ranges and date-shaped values: the deck value-ranges entry at the end of this file.)
  Tests `reality_engine/tests/test_deck_guards.py`.
- **Deck entity guard (T-242, 24 Nov 2026, Wolf).** Strict deck grade (`D:/RealityEngine/t242/deck_grade2/deck_grade2_strict.md`,
  verified 48/5/2/5): the reader already tags SIAM production and a market size `industry` and government capex
  `country`, but the script verified them. With `deck_guards`, a row whose `entity_scope` is industry, country, peer or
  customer is `not_company` (served labelled, never verified). Another company's statement inside a deck (Ambuja's
  balance sheet in ACC's deck) and an unnamed subsidiary's margin are still tagged `company` by the reader: prompt work.
  Grader warning: some decks print the value BEFORE its label (BLACKROSE p, 4 of 60 pages); grade by the arithmetic.

- **Deck page widening, two options (`reality_engine/v2/observations.py`, `pages_from_store`/`process_page`, T-242,
  25 Nov 2026, DeepSeek).** Both add deck pages the router today sends nowhere, both decide on the stored `reason`
  text in `routes.csv` (never rewritten), and both are off by default on their own:
  **`--deck-few-figures`** (`deck_few_figures`) also reads a deck page routed `no_figures` whose reason prints
  `N printed figures (fewer than 4)` with N in 1-3 (`FEW_FIGURES_REASON`): +2,307 pages on the 677 universe stores
  that hold a routes.csv, on top of the 4,683 `table_or_chart` deck pages read today.
  **`--deck-jumbled-min SHARE`** (`deck_jumbled_min`, float, 0 = off) also reads a deck `needs_ocr` page whose reason
  prints `text layer jumbled: label-dictionary share X` (`JUMBLED_SHARE_REASON`, `jumbled_share()`) with X >= SHARE,
  straight from its own text layer, no OCR words needed: +1,438 pages at 0.70, +2,483 at 0.65, +3,240 at 0.60 (the
  whole ladder, per-option samples in `tasks/t242_deck_widening_measure.md`).
  `process_page(..., text_source=...)` marks every row that verified against that layer
  `text_source='text_layer_jumbled'` (a page whose OCR words exist still reads on OCR: `ocr_read` wins and the marker
  is not applied); `evaluate_status` keeps the marker through `--recheck`. `run()` passes the marker only for a page
  that carries one, so the old five-argument `process_page` monkeypatch in tests still matches. The deck prompt is
  unchanged (`read_gate` fingerprint `ea5e621d2826`). Counts, the SHARE ladder and the 20 random additions per option
  (seed 21, first 300 characters of text) are in `tasks/t242_deck_widening_measure.md`, which also carries the
  no-model-call snippet that reproduces the counts. Tests in
  `reality_engine/tests/test_observations.py`: `test_deck_few_figures_option_reads_only_the_one_to_three_figure_pages`,
  `test_deck_jumbled_min_reads_only_the_pages_at_or_above_the_share`,
  `test_a_jumbled_deck_page_read_records_text_layer_jumbled_on_its_rows`,
  `test_run_forwards_the_widening_options_and_the_jumbled_marker`.
- **Annual-report useful sections (`v2/ar_sections.py`, T-242, 24 Nov 2026, Wolf).** `kept_pages(pages)` picks the AR
  table pages worth a hy4 read: MD&A, highlights, segment, operations (order book, capacity), subsidiaries (AOC-1),
  off-balance notes (contingent liabilities, related parties, borrowing terms, ageing, revenue split), ratios,
  disputes, material RPTs; a heading-zone drop section (audit, governance, notice, CSR/BRSR, primary statements,
  policies) wins; an unheaded page after a running kept section continues it. Measured on 120 universe stores: 3,309
  of 14,743 table pages kept (22%). Wired into `observations.pages_from_store`, `observations.run`, and the CLI via
  `--ar-sections` (off by default, `ar_sections=False`), filtering only `annual_report` pages and counting dropped
  pages under `dropped["ar_section"]` while leaving other document types untouched.
- **Annual-report selector round 2 (T-242, 24 Nov 2026, Wolf).** A hand audit of 80 pages (Sonnet, read-only,
  `D:/RealityEngine/t242/ar_audit/ar_audit.csv`) found the round-1 keep-list 42% precise with about half the useful
  pages dropped. `ar_sections` is now drop-list first: a heading-zone boilerplate section (audit, governance, notice,
  CSR/BRSR, employee benefits, primary statements, policies, and the XBRL note schedules: PPE, share capital, other
  equity, deferred tax, payables, inventories, EPS...) drops the page, except that a notes running header skips the
  primary-statement/policies/CSR drops (Eagle); keep headings for off-balance notes, material RPTs and subsidiaries need
  a figure table (`numeric_table`: >= 8 lines with amounts); any other figure table is kept as `table`; prose is
  dropped. `needs_ocr` pages have empty text and are dropped unless they continue a kept MD&A/risks/highlights section.
  120 universe stores: 8,055 of 14,743 table pages kept (55%). Re-audit of precision and recall before the AR pilot.
- **Annual-report selector round 3: safe drops + hy4 triage (T-242, 24 Nov 2026, Wolf).** The round-2 re-audit
  (`D:/RealityEngine/t242/ar_audit2/ar_audit2.md`) found the figure-table fallback 15% precise. Both audits (160 pages,
  `D:/RealityEngine/t242/ar_gold/gold.json`) now score any selector offline (`eval.py <module>`): round 1 39% precise /
  44% recall, round 2 27% / 81%, hy4 text-only triage 67% / 100% (`hy4_classify.py`, 198k input tokens for 160 pages).
  `--ar-sections` therefore drops only `SAFE_DROP` headings (notice, governance, audit, CSR/BRSR, remuneration, market
  data, cover letters, policies; 30 of 160 gold pages, no useful one) and empty pages, then asks hy4 `TRIAGE_PROMPT`
  per page; verdicts are cached in `C:/RealityEngine/t242/ar_triage.db`; an unparsed reply counts as useful and is
  not cached. Eagle's review: the triage runs in `run()` on the SAMPLED pages only (`triage_selection`: the seeded order, topped up until `--limit` useful pages, at most `TRIAGE_OVERSAMPLE`=3 x limit questions, after `read_gate.check` of `limit` reads), and `TRIAGE_PROMPT` is part of `read_gate.fingerprint('annual_report')`; `needs_ocr` AR pages have no text and are safe-dropped until their OCR words exist. The gold set wrote the triage definition, so a fresh hand audit of triage verdicts gates the AR bulk.
- **Transcript statements gate (T-242, Owner 24 Nov 2026).** Strict 60-row grades on `394_v2_reparsed4.db`: verified
  call NUMBERS 35/15/7/3 (58% right, 17% wrong+junk; five guard rounds 52-68%), verbatim STATEMENTS 47/11/0/2 (78%, 3%):
  `D:/RealityEngine/t242/grades/reparse4/` and `reparse4_statements/`. Owner chose: transcripts gate on statements;
  `apply_transcript_number_gate()` turns every verified transcript number/guidance row unverified
  (`transcript_number:` reason) after `build_observations` in both the read path and `--reparse`. The guards still run
  (their tests check the page check). A call number earns verified only from a filing we hold (results XBRL or a
  verified deck row, same company, measure and period within 1%): Eagle's corroboration matcher, separate step.
- **Call-number corroboration (`v2/corroborate.py`, tests `reality_engine/tests/test_corroborate.py`, T-242,
  24 Nov 2026, DeepSeek).** The other half of the transcript
  gate. A call NUMBER earns `verified` from a store row with the same symbol and normalised period (`Q2 FY27` ->
  `Q2FY27`), a compatible basis (a stated basis is required; an empty one takes consolidated then standalone, and the
  citation names it) and `value*scale` within 1% (0.05 absolute for percentages; with `value_high`, any filed value
  inside the printed range). `NUMBER_MAP` sends revenue_from_operations/pat to `fin_quarter_xbrl` then `ratio_panel`,
  pbt/total_income to the XBRL lines, ebitda and the `*_pct` margin/growth rows to `ratio_panel` (EBITDA has no XBRL
  line), and order.book/order.intake/capex/capacity/volume to `kpi_series`; a measure with no filed counterpart is
  counted and left alone. A GUIDANCE row matches the store's `guidance` row (same metric and target period, `said_on`
  within 120 days, low/high within 1%). A filed row is `pre_call` when its `known_at` is at most one day after the
  call's, else `post_call` (still a citation, it says the filing came later); unit families never cross, so a USD or
  tonne filing never corroborates a rupee number. The CLI copies `--obs` (never edits it) and rewrites only the
  matched rows' reason to `corroborated: <table>.<metric> <period> <basis> = <value> <unit> (<pre|post>_call)`:
  `python -m reality_engine.v2.corroborate --obs <db> --stores-root C:/RealityEngine/tg_build/full394 --out
  C:/RealityEngine/t242/394_v2_corroborated.db [--limit-symbols N]`. Measured 24 Nov on `394_v2_reparsed4.db`
  (350 stores, 262 symbols): 10,543 call rows considered, 352 corroborated (327 `pre_call` / 25 `post_call`;
  `fin_quarter_xbrl` 154, `ratio_panel` 146, `guidance` 52), 1,938 number rows with a counterpart unmatched, 7,932
  rows with no filed counterpart at all (6,648 number, 1,284 guidance; 2,874 distinct number measures), 407 empty
  period, ~7 s; the input DB is byte-identical after the run.
- **Quota handoff rule is per account (T-242, 24 Nov 2026, Wolf).** `ops_gate.quota_lines` raises "5-hour window at N%
  - hand work to..." only in the session whose `CLAUDE_CONFIG_DIR` (default `~/.claude`) is that account's config: the
  manager that received the work no longer gets blocked by the other account's full window until its reset.
- **Annual-report statement gate (T-242, 24 Nov 2026, `v2/observations.py`).** Strict grade of `pilot_ar_fy27.db`
  (60 rows, `D:/RealityEngine/t242/ar_grade/ar_grade.md`): verified R/P/W/J 42/8/10/0 -- every wrong row that mapped
  to a statement line was a SUBSET of the line or a wrong column (one bank balance as cash and cash equivalents,
  USD-only trade payables as the total, a deferred-tax line as inventories, a director's AOC-2 dividend as dividend
  paid, segment allocated expenses as total expenses). Owner 8 Nov: "XBRL stays as filed", so an AR page never
  verifies a statement line. `apply_ar_statement_gate()` turns every verified NUMBER row whose measure is a
  statement line unverified (`ar_statement_line:` reason); the row stays served, labelled. `STATEMENT_LINE` is
  derived from the vocabulary's own driver-tree node (the fourth `MEASURES` field): a money / money_per_unit measure
  on a balance-sheet, P&L or cash-flow node -- 133 ids, `STATEMENT_NODES`; six reviewed operating measures on those
  nodes keep every check (`OPERATING_MONEY_MEASURES`: capex.estimated, crude_oil_price, ebitda_per_kg,
  ebitda_per_tonne, realestate.presales, share_price), and an operating measure (capacity, volumes, order book,
  employees, segment KPIs) never matches. A declared `NEW:<id>` has no node, so a statement word in its name
  (`NEW_STATEMENT_WORDS`: assets, liabilities, payables, receivables, inventories, expenses, income, revenue, sale,
  cash, provisions, dividend, depreciation, eps, ...) marks it a statement line -- "equity" and "tax" alone are
  deliberately absent (a shareholding or a tax-dispute disclosure is not one). Wired by `apply_number_gates(rows,
  doc_type, page_text=...)` in the read path (`process_page`), in `--reparse` and in `--recheck` (the four row gates in
  the next entry run from the same call); `--reparse` now also rebuilds `annual_report`
  pages from `page_reply` with the reader's own inputs (text layer, words, deck as-of/basis, stored OCR text), and
  `--recheck` re-applies the gate so a recheck never re-verifies one. With `--reparse`, `--stores-root` means EVERY
  `cNN/cNN.db` under the root (Eagle, 24 Nov: it used to take the `--sample 5` seeded stores, so 197 of 200 AR
  pages came back `no_store`). Measured on a copy of
  `D:/RealityEngine/hy4_out/pilot_ar_fy27.db` (200 pages, 5,607 rows) with `--reparse`: verified 3,017 -> 1,124
  (1,878 rows gated; the rest of the change is re-parse input drift). Of the 60 graded rows: 9 of 10 W now
  unverified (the tenth, AVL `NEW:loyalty_rewards_given_away`, is a period error on prose, not a statement line),
  24 R and 2 P lost verified (all statement lines; XBRL is their authority), 25 rows stay verified -- W+J 1/25 = 4%
  (bar <= 5%). Tests `reality_engine/tests/test_ar_sections.py`; the transcript gate and its fingerprint
  (`e95108f16e65`) are untouched.
- **AR statement gate exemptions (T-242, Eagle review, 24 Nov 2026).** `is_statement_line` returns False for
  off-statement notes results XBRL does not hold (`OFF_STATEMENT_WORDS`: contingent, commitment, guarantee,
  related_party, rpt, aoc, subsidiary, ageing, disputed, segment), and `apply_ar_statement_gate` skips rows carrying
  segment/geography/product/customer/plant. Measured on the 200-page pilot rows: verified 3,017 -> 1,414 (was 1,124);
  graded W gated 9 of 10 (unchanged), graded R kept verified 21 of 42 (was 18); the 28 graded rows still verified
  are 21 R / 6 P / 1 W (75% right, 3.6% W+J).
- **Checkpoint grading note (T-242, 24 Nov 2026, Wolf).** An ungraded hy4 checkpoint is not an ops-gate breach while
  `ckpt_NNNN.grading.md` (grader job id and owner) is under 3 h old; after that it breaches again. A `.fix.md` still
  covers only a FAILED grade.
- **Deck "whose figure" prompt (T-242, 24 Nov 2026, Wolf).** The strict deck grade's 5 junk rows were all someone
  else's figure (SIAM production, government capex, Ambuja's balance sheet in ACC's deck, a media market size, RBIC's
  margin in Bosch's deck). `template_for('deck')` = `PROMPT + DECK_ENTITY_RULES`: the deck's company name and symbol
  (from the store's `company` table) and a whose-figure rule (company / subsidiary named in segment / peer incl. a parent; a reply scope "group" or "parent company" is peer on decks
  or group company / industry / country; unclear = not written). With `deck_guards`, a `subsidiary` row with no
  `segment` is `subsidiary_unnamed` (never verified). Deck fingerprint e6d289ddd672 -> ea5e621d2826 (annual_report and
  results unchanged); needs a fresh pilot and a 60-row non-author grade.

- **Transcript statement speakers (`v2/obs_speaker.py` `attach_statement_speakers`, T-242, 24 Nov 2026, DeepSeek).**
  The strict 60-row statement grade (`D:/RealityEngine/t242/grades/reparse4_statements/`) failed only on attribution:
  a null speaker on a page that opens mid-answer (SATIN p4, UNOMINDA p6, HINDZINC p5), the company name as speaker
  (ASHOKA "Ashoka Buildcon Limited", BHAGYANGR), a first name or initials alone (ANURAS "Gopal", ANGELONE "AK"), a
  reply with no question ("Yes, the model is similar.", TVSSCS) and a page-1 Reg 30 cover letter stored as a
  statement (ADANIPORTS p1; measured here on UNOMINDA p1 and KAMATHOTEL p1). Script-level fix, no prompt change:
  `attach_statement_speakers(rows, pages, symbol,
  company_names)` runs after `build_observations` in `reality_engine/v2/observations.py` (the `process_page` path and
  `--reparse`). A statement with no speaker is re-attributed by `attribute_document`: the last label before it on
  the page, else the last label of an earlier page, and a carried analyst/moderator label is refused. A speaker
  that is the company name (legal-form words stripped, so "ASHOKA" equals "Ashoka Buildcon Limited") is not a
  person: it is left as printed and the row goes unverified (`speaker_unresolved:`); a company label is never
  re-attributed to a nearby analyst label (BHAGYANGR p12 prints the company as the speaker beside an analyst's
  questions; the first cut borrowed that analyst's name, so the rule was tightened). What remains is resolved against the
  doc's management list (`management_pool`: the parsed roster plus turns carrying a management title): a single
  first name/surname or initials resolves when exactly one name matches, else the label is kept and the row is
  unverified `speaker_unresolved:`; a statement still without a label is unverified `speaker_unresolved: no speaker
  label...`; a statement under 8 words opening yes/no/right/correct/sure is unverified `no_referent:`.
  **Widening that guard (T-242, 25 Nov 2026) was built, measured and reverted -- not merged.** Five structural shapes
  (lowercase start = mid-sentence, a bare ordinal whose list is outside, a short reply whose topic is only a pronoun
  or a demonstrative, a short passage whose only figure is a percentage with no metric, plus the yes/no rule) flag all
  8 P rows of the fy27_v3 ckpt_0003 grade, but on that DB they turn 1,984 of 15,517 verified statements unverified
  (12.79%); the cheapest set that still covers all 8 graded rows is 5.99%, over the brief's 5% stop bar, so nothing
  shipped. Per-rule counts, the 30-row seed-5 sample and the three options (raise the bar / high-precision shapes only
  / gate at the answer layer) are in `tasks/t242_no_referent_v3_measure.md`.
  `build_doc_context` now skips a page-1 filing cover letter (its "Reference:" line read as a speaker and killed the
  roster), `is_cover_letter` needs 2 of 3 marks (scrip/BSE code/trading symbol/listing department/Regulation 30,
  "Sub.:", "Dear Sir/Madam") so a "BSE Scrip:" transcript cover (UNOMINDA) and a "Sub.:" Reg 30 intimation
  (KAMATHOTEL, ADANIPORTS) give no rows, and section headings/discourse markers ("Asset Quality", "Mobility",
  "First", "Finally") joined `_NON_SPEAKER_WORDS` after run 5 carried them as speakers. Measured on a copy of
  `C:/RealityEngine/t242/394_v2_reparsed4.db` with `--reparse --stores-root C:/RealityEngine/tg_build/full394`
  (2,000 pages, 0 `no_store`): statement rows verified 5,719 -> 5,456, unverified 3,029 -> 3,233, quarantined
  556 -> 546; statements with an empty speaker 1,628 -> 319 (17.5% -> 3.5%; none of the 319 is verified); 1,305
  speakers carried, 73 resolved to a full management name, 432 rows carry a `speaker_unresolved:` reason and 52 a
  `no_referent:` one. Of the 60 graded rows 46 of the 47 R stay verified; the one loss is the BHAGYANGR p12 R row,
  graded R only because the transcript itself prints the company name as the speaker -- the rule leaves a company
  name as printed and unverified. The NOCIL p1 cover-letter J row is gone; the 11
  P rows stay verified -- five now carry the right speaker (LUMAXIND "Deepak Jain", TDPOWERSYS "Nikhil Kumar", OIL
  "Abhijit Majumder", JUBLINGREA "Ambrish Dixit", TRIVENI "Tarun Sawhney") but their cut/tag faults are outside
  this guard, and REGAAL's "I have to calculate that" answer is not a yes/no reply. Tests: seven in
  `reality_engine/tests/test_obs_speaker.py` and guard 3b in `test_v2_guards.py`. The read-gate fingerprint is
  unchanged (`e95108f16e65`): only the prompt template and reader id are hashed, never this script.
- **Transcript question_context filled from the printed analyst question (`v2/obs_speaker.py` `preceding_question`, T-242, 25 Nov 2026, DeepSeek).** `hy4_out/obs_transcripts_394_v3.db` holds 26,990 verified statements, 8,597 of them (31.9%) with an empty `question_context`; the strict statement grade counts a referent as present only when `question_context` holds it, so a passage whose only referent is "that"/"it" (or a short yes/no reply) stays P even with the analyst's question printed immediately above it. Script fix, no prompt change: `attach_statement_speakers` fills an EMPTY `question_context` from the printed Q&A. The statement is located on its page with `find_observation_pos`, the printed `Name:` labels before it are walked back at most two pages nearest first, the passage's own turn is skipped (its answer label, or the analyst's label when the answer is unlabelled), and the turn before it must be a questioner -- on the doc's analyst roster, or a speaker the moderator has just announced ("next question is from the line of ...") -- whose text carries a question cue. It is stored as `Q (<name>): <text>`, whitespace-flattened and trimmed to 300 characters. A management turn in that position, a generic role label ("Management:") or opening remarks gives nothing; a model-written question is never replaced. `_flex_regex` normalized straight and curly quotes with two chained `.replace` calls that nested a character class (`['['’]]`), so a statement holding "FY '26" was never found on its page by `find_observation_pos` (which also feeds the speaker carry and the label checks); one `re.sub` per quote form fixes it. Measured on a copy of the v3 DB (`sqlite` backup into `.tmp`, `REALITY_RAW_FETCH=0`, stores `C:/RealityEngine/tg_build/full394`): **385 of the 8,597 empty verified statements filled (4.5%)**; the rest are opening-remarks/presentation passages (no question is printed before them), answers preceded by another manager's turn, and Q&A in calls whose text never assigns a questioner (no roster line and no moderator announcement), so they stay empty by design. The 30-row sample (seed 11, `.tmp/qc_sample30.jsonl`) attaches the question printed immediately before each answer; all 30 read as that answer's question, two of them (TEXRAIL p8) drawn from a two-part question the answer covers in part. A scoped `--reparse` of the same copy (one CAPACITE transcript via `--only`, same stores, no model call) writes 9 questions on that call's page 5 into `.tmp/obs394_v3_cap.db`; the full 9,461-page re-parse runs ~50 minutes and was not finished in this worker's window, so the 4.5% share is the same function applied to every empty verified row of the copy. Tests: five in `reality_engine/tests/test_obs_speaker.py` (same page, previous page, opening remarks, a management label between, the model's question kept). Locally 27 of 30 pass; the other 3 use pytest's `tmp_path` and cannot create it under this worker's sandbox (ACL denial, independent of this change). The v3 transcript fingerprint `2fae7ddac53e` is unchanged (only the prompt template and reader id are hashed).
- **Statement window: sentence snap and referent widen (`v2/obs_speaker.py` `widen_statement`, T-242, 26 Nov 2026, DeepSeek).** The 394 surprise audit 2 (dsh 76ad80de, 53 right / 7 partial / 0 wrong / 0 junk) failed only on statements that began after the words giving them meaning (`this materializes`, `both of these`, `this increase`, `that range`, `The brand`, `those issues`, and a page-opening fragment). Script-only, page-local, no prompt change (v3 window fingerprint `2fae7ddac53e`): `attach_statement_speakers` calls `widen_statement` for every statement before attribution. (1) **Sentence snap:** when the text before the statement in the same printed turn does not end at `. ! ?`, the start moves back to that sentence's start; a page cover/registration/roster block (phone/email/CIN/dial-in lines, a bare `Label:` line, 2+ honourific name lines, a month-date line) is never crossed, a designation label `extract_turns` rejected (`Mr. Karan Bhagat - MD & CEO, 360 ONE WAM:`, rejected there because its hint carries "360") or a section heading (`Outlook: ...`) still bounds the turn, and a printed bullet is dropped from the start. (2) **Referent widen:** when the first sentence opens on / carries an anaphor (pronoun/demonstrative, `both of these`, `the same`, or `the <lowercase common noun>` outside the self-contained list) and `question_context` holds none of its content words, the previous sentence of the same turn is prepended (one sentence, at most 60 words); never across a label, into an analyst's question (the `Q (Name):` in a stored question counts as the asker), or the page start. (3) When neither is possible (the sentence or its referent starts on an earlier page/turn), the statement is left alone and `status_reason` gains a detail note `referent_outside_window:` with `status` unchanged. Measured in-process over every statement (`tasks/t242_statement_window_measure.md`): `tx394_v3_r4.db` 2,537 snapped + 5,026 widened = 7,222 of 55,219 changed (13.08%), 4,697 noted; `fy27_v3_r3.db` 1,159 + 2,836 = 3,821 of 27,951 (13.67%), 2,228 noted; 0 non-verbatim and 0 label crossings in both. Six of the 7 audit rows widen (#6/#20/#26/#27/#29/#30); #37 (POONAWALLA p21) opens mid-sentence at the top of a continued page, so it is noted, not widened, as step 3 requires (widening would pull text from the previous page and break the verbatim-substring invariant). Graded packs: 2 of 48, 5 of 48, 2 of 49 and 5 of 45 R rows change in `regrade_fy27_r3`, `tx394_ckpt6`, `audit_tx394` and `tx_fy27_surprise1` (every change still verbatim and by the same speaker); `regrade_tx394_r4`, `tx394_ckpt7` and `tx394_ckpt8` have no per-row grades file on this laptop and change 7/7/5 rows. Tests: 11 new in `test_obs_speaker.py`. **T-242 r3 (26 Nov, DeepSeek): a connector/demonstrative fragment also widens.** The 394 r2 grade still counted five passages as fragments whose figure/subject sat in the previous sentence of the same turn while `question_context` already named the topic, so the r2 rule skipped them (`NITINSPIN` #39, `HINDZINC` #21, `KRN` #44, `JDCABLES` #53, `ADANIPOWER` #9). `widen_statement` now, before the anaphor check, prepends that previous sentence when the first sentence opens on `And/But/So/Also/Now/Then/This/That/These/Those/It/Almost/With/Despite/However/Hence/Therefore` or `we will get`/`we are expecting`/`we expect to` and the previous sentence of the same turn holds a figure (still one sentence, <= 60 words, never across a label/analyst question/page start). Measured on the fresh 394 r3 reparse (`tasks/t242_statement_r3_measure.md`): 3,985 statements widen by this fragment rule across the copy, including all five graded fragments (the P rows above); the r2 anaphor rule adds 0 (it was already in the r2 copy); no R row of the r2 grade changes beyond `period`.
- **Exact repeat rows are dropped by `--recheck` (`v2/observations.py` `dedupe_repeats`, T-242, 26 Nov 2026).** The live `obs_transcripts_394_v3.db` was reported to hold 29,966 repeats of the same `(doc_key, page, measure, value_text)`. That key also matches distinct rows: statement/guidance rows print no `value_text` (one MACPOWER speaker's 30 different statements on page 24 share it) and two figures can share a value with different labels (`Total 0`, `North 0`). The rule keys the row's whole printed content (doc_key, page, record_type, measure, label/axis, value, unit, scale, period, basis, dimensions, statement, speaker, ...), so only an identical row is a repeat; it keeps the `verified` row first and then the lowest `observation_id`, deletes the rest, runs at the end of `recheck_db` (scoped to the re-checked pages with `--only`) and reports `stats['repeats_dropped']`. Measured: 0 exact repeats in both copy baselines (117,926 and 59,493 rows) and in the live DB (228,601 rows); the narrow key would have deleted 14,558 / 7,159 / 28,860 rows, among them 12,456 / 6,268 / 24,996 distinct statements. Test `test_dedupe_repeats_keeps_the_verified_row_then_the_lowest_id_and_scopes_by_page`. (`docs/FIX_LOOP.md` records the recheck behaviour.)
- **Deck final pass (T-242, Wolf).** `apply_parts_sum`/`apply_path_sum` re-verified market rows (Indian liquor market
  parts summing to its total) after the `not_company` guard; with `deck_guards` a final pass in `build_observations`
  downgrades any verified non-company or unnamed-subsidiary row. The same risk for a non-company row is now closed in
  every path by `gate_not_company` (next bullet); the remaining risk (a sum proof over any other earlier guard, on AR
  and transcripts too) is open: count first, then a structural rule.
- **Recheck never verifies a non-company figure (T-242, 26 Nov 2026, `reality_engine/v2/observations.py`).** The deck
  recheck copy `C:/RealityEngine/t242/deck_recheck/decks_r1.db` upgraded 537 rows against the live
  `D:/RealityEngine/hy4_out/obs_decks_fy27.db` (same 110,535 ids): 312 `not_company` (industry 165, country 125, peer
  16, customer 6) and 13 `subsidiary_unnamed`, because the old `hard_old` test listed only `parts sum to`,
  `geography_not_printed` and an unproven `scale`, so any `_proof` (inherited unit/period, a measure mapping) passed
  them as an upgrade. `recheck_db` now keeps `not_company` and `subsidiary_unnamed` hard (old status and reason kept,
  counted in `kept_hard_reason`), and one helper `gate_not_company(rows)` is the final invariant at the end of
  `apply_number_gates` (the read, `--reparse` and window paths) and in `recheck_db` before its UPDATE: a verified row
  whose `entity_scope` is industry, country, peer or customer becomes unverified with
  `not_company: a <scope> figure is served labelled, never verified` (an existing not_company reason is kept), counted
  in `not_company_gated`. Read-only measurement on `decks_r1`: 312 rows would change and **0 graded-R rows** (52 R in
  `C:/RealityEngine/t242/audit_deck1`: 50 verified company + 2 verified subsidiary); the 325 hard-reason upgrades
  (312 + 13) stay unverified while the other 212 upgrades (no_unit, scale, no_period) still upgrade. Tests:
  `test_recheck_keeps_a_not_company_row_unverified_even_with_a_proof`,
  `test_recheck_unverifies_a_stored_verified_industry_row`,
  `test_read_path_gate_never_stores_a_verified_industry_figure`; `test_observations.py` 175 passed.
- **Annual-report row gates (T-242, 24 Nov 2026, `v2/observations.py`).** The fresh strict grade after the statement
  gate was 49 right / 4 partial / 7 wrong (11.7% wrong, bar <= 5%); four wrong kinds were script-catchable from the
  row and its page. `apply_ar_row_gates(rows, page_text, company)` runs for `annual_report` inside
  `apply_number_gates(rows, doc_type, page_text=..., company=...)` (the read path and `--reparse` pass the page text
  and the store company name; `--recheck` calls the gates directly with the page text and the store company), after
  `apply_ar_statement_gate`, and changes none of the existing checks:
  (1) unit -- a unit with no alphabetic unit word (a lone `` ` ``) is gated `ar_unit_unknown`; a blank unit takes the
  page's ONE printed scale note (`(Rs. in lacs)`, `(₹ in million)`, `(Amount in Lakh)`, `(times)`) when the note's
  family fits the measure (a money note never lands on `count.shares`; a `(times)` note needs a ratio measure or a
  ratio/turnover label); a count/capacity noun used as the unit of a money measure ("- vehicle loans" -> unit
  `vehicle`) is gated the same way;
  (2) qualifier label -- an ageing/overdue bucket ("More than 3 years", "Less than 1 year", "0-30 days", "not due")
  or a transaction-phrase-plus-party label ("Purchase of raw materials Beekaylon Synthetics Private Limited") under
  a dictionary headline measure is a slice, not the measure -> `ar_qualified_label`; a party-only label is the row's
  dimension and stays, a NEW/ageing/related-party measure is exempt, and the transaction word must come before the
  party name ("Investment Services Pvt. Ltd." is a party, not a purchase);
  (3) narrative growth -- a percent row whose whole label is change words ("an increase of", "up by", "a growth of")
  names no measure -> `ar_narrative_growth`;
  (4) basis -- the page heading's `standalone|consolidated financial statements` overrides a disagreeing basis
  (`basis_source=page_heading`) when the page names exactly one of them (a page naming both changes nothing); a
  continuation page that prints no basis word anywhere and starts no statement / note / section of its own (none of
  'Notes forming part of', 'Notes to', 'Note N', 'Statement of Profit', 'Balance Sheet', 'Cash Flow', 'Independent
  Auditor' in its first 300 characters) takes the one basis the page before it heads (`previous_text`, passed by the
  read path, `--reparse` and `--recheck`; `basis_source='previous_page_heading'`), and a stated basis is never
  replaced by a carried one.
  Measured on the 60 graded rows of `pilot_ar_reparsed2.db` (`D:/RealityEngine/t242/ar_grade_fresh`, in-process,
  read-only): 5 of the 7 W handled (4 gated -- the ageing bucket, the related-party purchase, the narrative growth,
  the vehicle unit; 1 corrected -- the standalone-note basis) and all 4 P corrected (blank unit -> Lakhs / Times /
  Millions); 0 of the 42 R rows lose verified. The 2 W left are other kinds (bracket sign, year-column swap). On the
  whole 200-page sample (5,607 rows, 1,414 verified): 24 more rows gated (3 narrative, 7 unit, 14 qualifier) and 294
  unit/scale/basis corrections. The unit vocabulary also misses real words ("Percentage", "kilograms"); only a unit
  with no unit word or a label noun is gated (see the `ponytail:` comment in the function), so widening it needs the
  vocabulary, not this gate. Tests `reality_engine/tests/test_ar_sections.py` (6 new tests with their counters); the
  `read_gate` annual_report fingerprint stays `48d75aa69de7` (no prompt or template touched).
  Carried basis (25 Nov, dsh): 181 of 51,306 number rows, on 9 of the 2,256 pages of the 582 annual reports behind
  `obs_ar_fy27.db`, take the page before's heading, and 0 of them print a basis word later on their own page
  (Eagle's check; the stop rule was >5%). The 30-row sample (seed 9) is all continuation pages of a statement, note
  or auditor annexure headed on the page before (Axis Bank p503 standalone, Astec p262 consolidated, the Balte /
  Aimco Pesticides / Batliboi / Alfl auditor annexures standalone). Measured through the gate itself over every
  page, read-only (the full `--recheck` was stopped after 30 min CPU on the 2,256-page copy, and the gate is the
  only path that sets a carried basis); copy `.tmp/ar242/ar_basis_measure.db`, found rows in
  `.tmp/ar242/gate_pass.json` (the brief's `C:/RealityEngine/t242/reparse` is outside the worker's write fence).
  5 new tests (`test_ar_row_gate_carries_...`, `..._does_not_carry_onto_a_page_that_starts_a_note_or_statement`,
  `..._does_not_carry_the_basis_when_this_page_names_one_later_on`,
  `..._does_not_carry_a_basis_the_previous_head_does_not_single_out`,
  `..._never_replaces_a_stated_basis_with_the_previous_pages`): 30 pass in `test_ar_sections.py`.
- **Loader sources: T-242 reads served first; the widened deck read loads beside the primary (24-26 Nov 2026, Eagle).** `load_observations.OBS_SOURCES` entries that share a source are an ordered priority list: for each symbol the first db holding rows for it is loaded and the older dbs are skipped, so the gated T-242 reads (decks `hy4_out/obs_decks_fy27.db`, transcripts v3 `obs_transcripts_fy27_v3.db` then `obs_transcripts_394_v3.db`) replace the T-230/T-238 reads company by company, and a company hy4 has not reached keeps its older rows (annual reports stay on `t230/obs_ar_91_m.db` until an AR bulk passes). `SUPPLEMENTS` (26 Nov) loads a db BESIDE a source's primary instead of competing with it: `hy4_out/obs_decks_wide.db` (8,427 page reads, 7,566 distinct `(doc_key, page)` with observations: 87,592 verified / 64,150 unverified / 267 quarantined rows) re-read the few-figure and jumbled-text pages, and its page set holds every one of fy27's 4,185 pages, so the brief's "not in the fy27 page set" is true of the other 3,381 pages only. The loader appends only the rows on pages the primary source supplied none of, keeps `source='deck'` (the tools filter by it), marks `reader` with the db (`hy4-flash-free [deck_wide]`) and offsets `observation_id` by 10,000,000 (`SUPPLEMENTS`' 4th field; both dbs number from 1, so the offset names the wide rows in the tools' `provenance.row_id`); checks are looked up with the ORIGINAL id, so a verdict still lands on its row, and a reload deletes the offset rows first, so it is idempotent. Events: `EVENTS_PRIORITY` (round 7 since 25 Nov afternoon, see the live-gate entry; before that round 6 `t242/events_r6_fresh{4,3}.db`; round 5's `events_r5_*` copies are kept as history) then `EVENTS_DB` (t231), same rule; `filing_event` gets the union of the events dbs' columns (ALTER on old stores, e.g. `customer_desc`). Stats name the db used (`obs_db` keyed `deck` and `deck_wide`, `events_db`). Not run yet: store builds are paused (T-242); a universe filing_events run is still needed (rounds 7b/8 merged 25 Nov; fund_raise stays unverified until a fresh-store grade). Tests: `SourcePriorityTests` in `test_obs_wiring.py` and `test_load_observations.py` (4: page-disjoint add, idempotent reload, checks by original id, a symbol with no primary rows). Scratch load of 3 universe-store copies (CROMPTON, KEI, AGL): primary deck rows identical on id/doc_key/page/measure/value/period/basis/status/reader (632/495/306), +484/+116/+11 supplement rows on +112/+15/+2 pages, every supplement page absent from the primary's page set, second load unchanged.
- **hy4 reads loaded into the pilot stores; frozen copies for the frozen banks (T-242, 25 Nov 2026, Eagle; Owner's OK ~20:40).** The 24 symbols held both by a pilot store and a universe store (the registry stays pilot-first) got their hy4 `obs_fact` reads loaded into the pilot store (`load_observations._load_store(<pilot>, <symbol>)`, plan `C:/RealityEngine/t242/pilot_obs_plan.json`): bluestar, aurobindo (moved to C:/RealityEngine/aurobindo/ the same evening, ssd_only rule; registry repointed), n10 (6), pilot10 (BAJFINANCE), p20new (8), q12 (2), u8 (5). Each pilot store was first copied to `<store>_before_obs_2026-11-25.db` beside it (the registry scanner skips `_before_`): **frozen-bank scoring runs must pin `REALITY_PILOT3_DB` to those copies** so their numbers stay comparable with earlier runs.
- **Loader re-applies the live event gate (T-242, 25 Nov 2026, Eagle).** `load_observations._gate_event_rows` loads an event row `verified` only when its kind is in the CURRENT `filing_events.VERIFIED_KINDS` (empty since 25 Nov), whatever the source db says, so the t231 fallback (263 order_win + 147 fund_raise + ... verified) and the round-6 dbs (verified order wins) never serve a failed kind as verified; stats count the rows moved (`events_ungated`). `EVENTS_PRIORITY` now = round-7 dbs `C:/RealityEngine/t242/orderwin_r7d/events_r7d_fresh{5,4,3}.db` and `fresh6/events_r7_fresh6.db`. Tests `test_load_observations_gate.py`. Owner 25 Nov: load decks, universe transcripts and (once graded) order wins as soon as each passes.
- **Sonnet settles unverified hy4 rows (T-242, Wolf, 24 Nov, Owner: spare Wolf quota).** `python -m reality_engine.scripts.sonnet_settle --db <hy4 obs db> --stores-root <build root> --out D:/RealityEngine/t242/sonnet_settle/<set> [--max-pages N] [--pages-per-run N] [--max-runs-per-window N]` sends one bare headless `claude -p --model sonnet --effort medium` run per 12 pages (`--pages-per-run`, default 12) with each page's text (first 12,000 chars) and its UNVERIFIED company number rows; Sonnet answers confirm / fix (period, unit, scale, basis, segment) / reject / unsure with an evidence snippet and header. Verdicts go to `<out>/verdicts.jsonl` keyed by observation_id; the hy4 DB is never written, so a bad fix rolls back by dropping the verdict. One run at a time on Wolf's config (`SONNET_SETTLE_CONFIG=C:\Users\user1\.claude` runs it on Eagle's account, Owner 24 Nov while Wolf's window is spent). It stops with exit 0 and no sleep loop, for a person to resume: when its usage reading is older than 5 min (the file only refreshes when Wolf's interactive session prompts, so a stale read must never be trusted), when Wolf's 5-hour use is >= 75%, or when this script has already fired `--max-runs-per-window` runs (default 25) in the current 5-hour window. Each run appends `{ts, five_hour_resets_at, cost}` to `<out>/runs.jsonl` keyed by the reading's `rate_limits.five_hour.resets_at`, and only runs of the current window count. The call is bare (`--tools ""`, `--setting-sources ""`, `--strict-mcp-config` with `--mcp-config '{"mcpServers":{}}'`, cwd `<out>/bare`), so no tools, MCP servers, settings, CLAUDE.md or memory load. Test `reality_engine/tests/test_sonnet_settle.py` covers the stale exit, the 75% stop, the per-window cap and the bare command line. Deck pilot (1,265 rows): 511 confirm, 379 fix, 98 reject, 277 unsure; strict DeepSeek grade (seed 7171) confirm 29R/1P/0W, fix 29R/1P/0W, reject 9 agree / 1 disagree, so confirm/fix may be served labelled `model_checked` and reject is advisory only (never deletes a row). Not for transcript call numbers (filing match only, ruling 24 Nov). Served (24 Nov): `load_observations.CHECKS` maps a source obs db to its verdicts files; the loader adds `check_status` (`model_checked` for confirm/fix, `model_rejected`, `model_unsure`), `check_fields` (a fix's corrections, JSON), `check_evidence` and `checker` to `obs_fact` (ALTER on old stores), and `_obs_rows` returns them as `check` {status, by, evidence, corrected}; the row's own status and fields never change (test `test_model_check_is_served_labelled_and_keeps_the_row`). Open: a fix with no changed field is a confirm. (Ranges now fill `value_high` and date-shaped values are gated `date_value` in `build_observations(deck_guards=True)`; see the deck value-ranges entry below.)
- **Deck value ranges and date values (T-242, 24 Nov 2026, `v2/observations.py`).** Two number-row defects the
  strict deck grades caught, fixed in script with no prompt change (`read_gate.fingerprint('deck')` stays
  `ea5e621d2826`): (1) a printed range ("₹22–25 Crore", "22–25%", "15-16 billion") was stored with `value` = the low
  end and `value_high` empty, so a served 22 read as a point; with `deck_guards`, `deck_range_high` fills
  `value_high` with the high end (same printed scale/unit) when `value_text` holds exactly one range and the stored
  value is its low end, and notes `range:` in `status_reason` without changing the row's status. 'FY25-26',
  '2025-26' and 'Q1-Q2' are periods and '-25%' is a minus, never ranges. (2) a date/quarter/FY stored as a number
  ("Start of Production (SOP): Q1 FY28" as value 1.0 with no unit, ACC's "20 Jul'26" as 20) is not a quantity: with
  `deck_guards`, `deck_date_value` makes the row `unverified` with `date_value: a date/quarter/FY is not a quantity`
  (a bare year counts only when the row prints no unit, so "1989" in INR Mn stays a money value). Deck-only; other
  doc types are unchanged. Measured in-process, read-only, on the 4,594-row deck entity DB
  (`D:/RealityEngine/hy4_out/pilot_decks_entity.db`): (a) 11 rows gain `value_high` (4 verified, 7 unverified, e.g.
  ACCELERATE p3 `NEW:group_revenue_run_rate` `₹22–25 Crore` 22 -> 22/25, ADANIPORTS p37 `mix.share` `~25–30%`
  25 -> 25/30, AMBER p12 `ebitda_margin_change_bps` `50-100 bps` 50 -> 50/100); (b) 21 date-shaped rows, all already
  unverified, 0 verified rows turn unverified (under the 50-row stop), e.g. BELRISE p12 `Q1 FY28`, ACC p13
  `20 Jul'26`, BCONCEPTS p31 `2030`. Tests `reality_engine/tests/test_deck_guards.py` (5 new tests).
- **Annual-report fresh2 rules: net-cash sign and another reporting entity (T-242, 24 Nov 2026, `v2/observations.py`).**
  Two more script-catchable wrong rows from the fresh2 strict grade (57 right / 0 partial / 3 wrong, exactly at the
  70%-right bar). (1) net cash sign: a verified AR number row whose `printed_label` or `series_title` says "net cash"
  (not a "net cash flow"/"net cash from"/"net cash used in" line) under a `net_debt*` measure is the opposite of net
  debt and goes unverified `ar_net_cash_sign:`; e.g. ANTHEM's "Net cash / EBITDA" chart bars were stored
  `net_debt_to_ebitda`. (2) other reporting entity: when the page head (first 300 characters, the basis rule's
  window) names a company followed by "financial statements" / "Notes to" / "Balance Sheet" / "Statement of
  Profit", or the page's printed running header reads `<COMPANY> | FINANCIALS` / `| ANNUAL REPORT`, and the name is
  not the store's own company, the rows are that entity's statements: `entity_scope='subsidiary'`,
  `segment=<that company name>` and unverified `ar_other_entity:`. The own-company comparison strips a leading
  "The", reduces names to letters and digits ("A. K." == "AK") and reads a shared 12-character head as own (an
  abbreviated store name, "Bombay Dyeing & Mfg" vs "The Bombay Dyeing and Manufacturing", is the company's own
  page); a row already labelled that subsidiary keeps verified. The caller passes the store company name; without
  it rule 2 does not run. Measured in-process on `C:/RealityEngine/t242/pilot_ar_gates.db` (read-only, 200 pages /
  5,607 rows; page text from `C:/RealityEngine/tg_build/universe_fy27/cNN/cNN.db`): 5 ANTHEM net-cash rows and 6
  Blue Dart Aviation ratio rows (page 279, the W #57 ROIC among them) gated; 0 of the 57 graded R rows lose
  verified; W #10 and W #57 are caught (W #21, an undated protest payment, is outside these rules and stays
  verified). Tests: 3 new in `reality_engine/tests/test_ar_sections.py` with their counters ("Net cash flow from
  operating activities" stays verified; a page headed with the company's own name stays `company`). The
  `read_gate` annual_report fingerprint is unchanged (`48d75aa69de7`): no prompt or template touched.
- **Deck rows take their basis from a per-period page footnote (T-242, 24 Nov 2026, `v2/observations.py`).** A deck
  footer can pair each period with its own basis ("FY26 CONSOLIDATED, FY25 STANDALONE", or two lines "FY26
  Consolidated" / "FY25 Standalone"); the page-level `detect_basis` / `page_basis` read one word for the whole page,
  and `page_basis` accepts a bare "standalone" but not a bare "consolidated", so BAIKAKAJI p33 (obs 30422) stored
  the FY26 cell (11.37 Rs Cr) `basis='standalone'`. With `deck_guards`, `page_footnote_bases(page_text)` finds the
  period-basis pairings (`PAGE_BASIS_PAIR_RE`) only when two or more distinct periods are paired;
  `fiscal_year_key` normalises FY26 / FY2026 / FY 2025-26 to '26' and row periods are compared at the same annual
  granularity (a "Q1 FY26" / "H1 FY26" period is not the year and stays untouched). Each number row whose period is
  one of the paired years takes that basis with `basis_source='page_footnote'`. One pairing or none: no change (the
  existing `footnote_basis` and page rules stay). A period missing from the pairing keeps the page result.
  `--recheck` applies the same rule for deck pages, so a fresh read and a recheck agree. Measured in-process,
  read-only, on the 476 docs / 16,695 pages behind `D:/RealityEngine/hy4_out/obs_decks_fy27.db`: 51 pages print a
  period-basis pairing, 3 pair two or more; 56 of the 66,653 number rows would change basis (16 verified / 40
  unverified), under the 300-verified stop. Examples: BAIKAKAJI p33 FY26 balance-sheet rows standalone ->
  consolidated; the other two are the same template page (8562ffcf p33) and a cash-flow page with "FY26
  Consolidated" / "FY25 Standalone" on separate lines (f9e69bcc p21). No prompt or template change:
  `read_gate.fingerprint('deck')` stays `ea5e621d2826`. Tests: 3 new in
  `reality_engine/tests/test_deck_guards.py` (17 pass).
- **Deck row gates from the 60-row surprise audit (T-242, 25 Nov 2026, `reality_engine/v2/observations.py`).**
  `apply_number_gates(..., doc_type="deck")` and `recheck_db` (for `doc_type="deck"`) now call
  `apply_deck_row_gates(rows, page_text)` with three script-level gates (no prompt change;
  `read_gate.fingerprint('deck')` stays `ea5e621d2826`):
  (1) `deck_bound_reason`: marks a verified row unverified (`deck_bound_not_exact: ...`) when `value_text` or
  `printed_label` puts a true bound (`>`, `<`, `≥`, `≤`, `>=`, `<=`, `over`, `more than`, `less than`, `above`,
  `below`, `up to/upto`, `at least`, `exceeding`) right before the row's number (excluding Balance Sheet
  `"other than ... above"`, `"& above"`, and `"respectively over"`; printed approximations `~`, `nearly`,
  `approx/approximately` stay verified), catching `>10,000` (BANKBARODA) and `>100% YoY` (AEQUS);
  (2) `deck_combined_label_reason`: marks a verified row unverified (`deck_combined_label: ...`) only when BOTH
  sides of `&`, `and`, or `+` in `printed_label` match the `DECK_COMBINED_CONCEPTS` financial-measure vocabulary
  (revenue/sales, income, other income, EBITDA, EBIT, PBT, PAT, profit, margin, GNPA, NNPA, goodwill, intangibles,
  share of profit/associate/JV, ATMs, cash recyclers, branches, deposits, advances, AUM, opex, capex), the stored
  `measure` names only one side, AND the combined label carries ONE figure (skipping labels/page lines with >=2
  figures, `'respectively'`, or `X & Margin` / `X & X Margin` / `X & Growth` pairs). Keeps `'EBITDA and PAT margins
  for Q2 stood at 22.1% / 10.5%'`, `'GNPA & NNPA stood at 0.29% and 0.12%'`, `'EBIT Margin & PBT Margin ... 8.0%'`,
  and `'EBITDA & EBITDA Margin'`; catches `'Other income & share of associate'`, `'Goodwill & Intangibles Assets'`,
  `'ATMs and cash recyclers'`, and `'Revenue + Other Comprehensive Income'`;
  (3) `heading_basis(page_text, SECTION_BASIS_RE)` (shared helper extracted from `apply_ar_row_gates`): fills an empty
  `basis` with `basis_source='page_heading'` when the first 300 characters of the page name exactly one of
  `Consolidated` or `Standalone` (fixing BLUESTONE p40 `'Consolidated | INR mn'`); the ALLTIME p12 starred-column
  case (`H1FY27*` / `*Consolidated`) is left untouched and documented as known.
  Measured read-only on a SQLite backup copy of `D:/RealityEngine/hy4_out/obs_decks_fy27.db` (66,526 verified number
  rows, `REALITY_RAW_FETCH=0`, pages from `C:/RealityEngine/tg_build/universe_fy27`): Rule 1 changes 81 (0.12%),
  Rule 2 changes 11 (0.02%), Rule 3 fills 242 (0.36%), all under the 4% stop bar. Tests: 4 new tests in
  `reality_engine/tests/test_deck_guards.py` (21 pass).
- **Results row gates: non-figures, entity scope, holding/fragment values, the unit line (T-242, 25 Nov 2026,
  `reality_engine/v2/observations.py`).** The first strict 60-row results grade
  (`D:/RealityEngine/t242/grades/results_pilot_b9dfba35.md`, `D:/RealityEngine/hy4_out/obs_results_pilot.db`) was
  33 R / 12 P / 6 W / 9 J: years and serials from results notes stored as figures, the company's own cash flow
  tagged subsidiary, an associate's PAT and another company's holding stored as the company's, a value read off a
  longer printed figure, and the "Rs in lakhs" line lost. `apply_results_row_gates(rows, page_text, company,
  previous_text, stats)` now runs for `doc_type="results"` inside `apply_number_gates` and in `recheck_db` (no
  prompt change): (1) `results_junk_reason` sets `quarantined` for a date printed as the value
  (`RESULTS_DATE_TEXT_RE`), a time, a whole year 1900-2100 with no unit that the row's own period/label prints as a
  date or whose measure is a reference (`RESULTS_REFERENCE_MEASURE_RE`: statutory/legal/circular/reference year), a
  section/rule/regulation/scrip-code serial (unit empty, integer printed in the label beside a reference word), or
  a percent that only repeats a non-growth condition in its own label (a `share`/`margin`/`ratio`/`growth`/`pct`
  measure and an `AR_CHANGE_WORD_RE` label are spared); (2) `results_scale_note` reads the page's printed scale
  line, bracketed or bare and with an OCR'd scale ("Figures~ ln l akhs", "(Rs. in lakhs, unless otherwise
  stated)", "(₹ in lacs)"), and an empty unit or a misspelled scale word ("l akhs", "(Rupees in Lakll )") takes
  it — the page's line first, else the same line on the three pages before it (`previous_pages_text`), a known
  unit is never replaced, and date/quarter-end measures are skipped; (3) `_results_scope_reset` resets
  `entity_scope='subsidiary'` to `company` when the page head begins with the store company's name and the row's
  series/page names its own cash-flow/balance-sheet statement (unless `_ar_keep_subsidiary_scope` protects a named
  subsidiary table), while `_results_associate_reason` marks an associate/JV figure (its group/series names the
  associate) unverified when the label does not itself name the associate line; (4) `_results_holding_reason` marks
  a `count.shares` row whose value's sentence is an equity stake/holding in another company unverified, and
  `_results_fragment_reason` marks a bare integer that is only the start of the longer figure printed right after
  its own label ("5" for "55.43"). Measured on a copy of the pilot DB (`REALITY_RAW_FETCH=0`, 188 pages from the
  145 stores that hold its documents, `--recheck --doc-types results`; `.tmp/results_recheck5.db`): 5,430 rows,
  verified 1,477 -> 1,421; junk 175 rows (55 of them verified, 3.72%), unit 715 (119 verified, 8.06%), scope reset
  200, associate 1, holding 2, fragment 1 — every rule under the 10% verified stop bar. Of the 60 graded rows, 0 R
  changed: the 9 J are quarantined, 33/51/60 unverified, 5/6/27 now `company`, and the 7 lakh rows
  (1,3,10,16,25,35,43) carry `Lakhs`/scale 1e5. Tests: `reality_engine/tests/test_results_gates.py` (16 pass); the
  per-rule and 60-row samples are in `tasks/t242_results_measure.md`.

- **Results row gates r2: cash-flow measure kind, basis, period duration, scale inheritance, JV/associate scope
  (T-242, 26 Nov 2026, `reality_engine/v2/observations.py`).** The results ckpt_0001 strict grade
  (`D:/RealityEngine/hy4_out/obs_results_fy27.db.audit/ckpt_0001.fix.md`,
  `C:/RealityEngine/t242/grades/results_ckpt0001_3639e519.md`) failed 40 R / 20 P / 0 W / 0 J: every P was a right
  value with a weak attribute. `apply_results_row_gates(rows, page_text, company, previous_text, stats,
  previous_page_text, doc_note, doc_dual_statement)` adds, for results pages only (no prompt change): (1) a
  cash-flow statement line (page or the one page before headed "cash flow") that ends in "paid", or carries
  "Increase/(Decrease) in", "(Increase)/Decrease in", "Proceeds from", "Repayment(s)" or "Payment of" never keeps
  the P&L / balance-sheet measure of the stock it moves: it takes the dictionary's cash-flow measure when one
  names the line (`direct_taxes_paid`, `cash_generated_from_operations`, `changes_in_working_capital`), else a
  `NEW:<line>_cash_flow` id and `unverified` (`results_cash_flow_measure`); a row already carrying a cash-flow
  measure, an `changes_in_*` measure or a `NEW:` id that names the flow is untouched. (2) `basis`: the page's one
  `standalone`/`consolidated` word sets it (`basis_source='page_heading'`), else the one page before carries it
  (`previous_page_heading`); `_results_doc_context` scans each document's `doc_page` once (cached) for its single
  printed scale and for both a `Standalone …` and a `Consolidated …` statement heading, and when the document
  prints both statements while neither page names one, a verified dictionary-measure row is `unverified`
  (`basis_unstated`; a `NEW:` measure is left alone). (3) `period`: a bare year ("2026") or a release/press date
  ("May 13, 2026") as the row's period is `results_period_not_a_period`; when one end date is printed under two
  durations ("quarter ended …" and "year to date … ended") and the row stores the bare date,
  `results_period_duration_missing`. (4) `unit`: a currency-only unit ("Rs.", "₹") whose scale is 1 takes the
  page's scale line, else the three pages before it, else the document's one printed scale (`results_unit`,
  `results_doc_units`); a per-share measure (EPS, DPS, book value / face value per share) never takes a money
  scale — the currency is kept and `scale` reset to 1 (`results_per_share_unit`). (5) `entity`: a "share of (net)
  profit/loss … joint venture/associate" line is that entity's figure (`entity_scope` jv/associate; the pipeline's
  `gate_not_company` holds an unnamed one unverified) and a share of loss printed unsigned is stored negative
  (`results_share_of_loss_sign`); a business the page says is "not consolidated … equity accounting" is the
  associate's figure, `basis` cleared, unverified (`results_equity_accounted`).
  Measured with a scratch script calling the same gate over the 49,993 rows of a copy of `obs_results_fy27.db` and
  the stores' `doc_page` texts (1,858 pages, no model, no fetch): verified 14,171; 1,201 verified rows become
  unverified across all five rules, no single rule over the 3% stop: `basis_unstated` 380 (2.68%), period
  duration 281 (1.98%), bare year/release date 239 (1.69%), cash-flow lines 277 (1.95%), equity-accounted 24;
  625 cash-flow lines are remapped in all (348 were already unverified) and 291 per-share rows lose their money
  scale with status unchanged. The 40 graded-R rows of `results_ckpt1` keep their status (row 42 only gains
  `basis='standalone'`). The 20 P rows: 2/16/25 `basis_unstated`, 30/36/37/43 cash-flow `NEW:` + unverified,
  31 bare year, 33 basis + release date, 35 associate + basis cleared, 46 EPS unit `₹`, 59 duration, 60 jv with
  value −8,193.50; 8/48/51/52 now carry their basis (48/51/52 stay verified; 52 also Lakhs), 11 Lakhs; 24 (the
  misaligned OCR row) and 26 (its page prints no duration word at all) are unchanged. A full `--recheck` of a copy
  was started but spent > 25 min loading page words/PDFs and was abandoned; the gate path is the same function.
  Tests: `reality_engine/tests/test_results_gates.py` 26 pass (13 new); the four acceptance files 275 pass. Under
  the Windows sandbox pytest's 0o700 temp dirs are unlistable, so the run used `.tmp/pt_tmp_plugin.py`
  (`-p pt_tmp_plugin`, `T242_TMPROOT` a workspace dir) as a test-runner-only tmp factory; the acceptance commands
  themselves error at `tmp_path` setup there for the 5 tests that use it.
- **Results row gates r3: scope backing, cash-flow "Adjustments for", current/non-current, standalone-only basis, statute refs, flow duration fill (T-242, 26 Nov 2026, `reality_engine/v2/observations.py`).**
  `results_r2` fresh grade failed 28 R / 23 P / 8 W / 1 J (`C:/RealityEngine/t242/results_grade_r2/fix.md`). Six
  script-only rules added in `apply_results_row_gates`, `junk_ordinal_reason`, `_scan_results_doc_context`,
  `_results_doc_standalone_only`, `apply_number_gates`, and `recheck_db` (no model calls, no DB writes):
  (1) `_results_scope_reset` keeps `subsidiary`/`parent` only when a different named entity heads the table/note
  (`_results_other_entity_heading`, OCR-tolerant `_results_same_company`) or an audit-review/qualification note
  summarizes subsidiaries, and otherwise resets company-statement rows to `company` keeping `verified` (`#3`, `#23`,
  `#35`, `#47`); (2) `_results_cash_flow_reason` also checks `series_title`/`group_path` for cash-flow headings and
  maps operating `"Adjustments for"` lines (`_results_in_operating_adjustments`) away from P&L measures to
  `NEW:*_cash_flow` + `unverified` (`#46`, `#56`); (3) `_results_current_mismatch_reason` checks `Non-current` vs
  `Current` section headings (label/axis/group or balance-sheet section above) and maps to the dictionary twin
  (`_MEASURE_FAMILY`) when one exists, else marks `unverified` (`#9`); (4) `_scan_results_doc_context` /
  `_results_doc_standalone_only` strips negated/not-applicable/labour-code mentions and sets `basis='standalone'`
  (`basis_source='doc_standalone_only'`) when a standalone-only doc carries `basis='consolidated'` (`#5`);
  (5) `junk_ordinal_reason` (`_junk_statute_reason`) drops statute/clause references (`Section 143(10)`, `Regulation
  33`, `Schedule III`, `Rule 3(1)`) and `apply_results_row_gates` / `recheck_db` drop them (`#39`);
  (6) `_results_duration_dates` + `_results_period_reason` fills missing durations on flow rows (`RESULTS_FLOW_MEASURES`
  and flow `NEW:*`) from column headers (`Quarter ended`, `Three months ended`, `Half year ended`, `Nine months ended`,
  `Year ended`), keeps balance-sheet `"As at"` rows unchanged, and marks unresolvable/ambiguous flow rows `unverified`
  (`results_period_duration_missing`). Dry-run over all 60 `results_grade_r2` pack rows: 0 / 28 R touched, every W/J
  and resolvable flow P handled. Tests: 39 pass in `reality_engine/tests/test_results_gates.py` (32 at r3, 7 added at
  r3b); 294 pass across the four acceptance files.
- **Results row gates r3b: the duration header the parser missed, and an adjustment line that already names its own
  line (T-242, 26 Nov 2026, `reality_engine/v2/observations.py`).** Wolf's check of the r3 recheck copy
  (`C:/RealityEngine/t242/results_recheck/results_r3.db`) found 6 rows graded R in the two packs downgraded: a flow
  period whose duration is printed but not matched, and three cash-flow ADJUSTMENT lines stored under a `NEW:` id
  that already names the line. `_results_duration_dates` now (1) reads the corpus's "Vear" text-layer spelling as
  "year" (`RESULTS_OCR_VEAR_RE`; ALOKINDS p7 "for the Half Vear Ended" -> `Half year ended 30.09.2025`), (2) matches
  "ending (on)" as well as "ended (on)" (`RESULTS_DURATION_DATE_RE`, `RESULTS_COL_GROUP_RE`; ALUFLUOR p18
  "previous reporting year ending on 31-March-2025"), (3) completes a date the page does not resolve from the page
  before (`_results_duration_dates(page_text, previous_text)`; only a single-duration header is carried, so an
  ambiguous "quarter and year ended" header resolves nothing), and (4) reads an annual cash-flow statement's bare
  31 March columns as years when its title names no duration (AKSHOPTFBR p11 "for the izar ended March 31 2026"),
  never overriding a title that does name one (a half-year statement). `_results_cash_flow_reason` remaps only a
  dictionary P&L/BS measure or a `NEW:` id that is a plain line name (`_results_cf_is_statement_line` with
  `RESULTS_CF_PLAIN_HEAD_RE`), and leaves a `NEW:` id that already names its own adjustment line ("..._adjustment",
  "from investing activities", "derecognition ... amortised cost") and a label that says "Adjustment"/"(cash flow)"
  untouched. Measured with a full `--recheck` of a fresh copy of `obs_results_fy27.db` (`REALITY_RAW_FETCH=0`, the
  681 stores under `C:/RealityEngine/tg_build/universe_fy27`, 1,858 pages; `.tmp/r3b/after.db`): verified 14,171 ->
  11,399 (-19.6%, -551 against r3's 10,848); rule hits `results_period` 8,788 (was 9,669), `results_duration_filled`
  8,269 (was 7,419), `results_cash_flow` 1,842 (was 2,420), `results_scope_reset` 2,961 and `results_dropped` 760
  unchanged; 0 status changes on the 68 graded-R rows of `results_ckpt1` + `results_grade_r2` (14 attribute fills:
  8 printed durations, 6 bases), the six r3 downgrades stay verified, and the r2 W/J fixes hold (the scope rows are
  `company`, `interest_income` / `NEW:rental_income` -> cash-flow ids, `current_tax_assets_net` unverified, the ALKEM
  statute row dropped). Tests: 7 new in `reality_engine/tests/test_results_gates.py` (39 pass); 294 pass across the
  four acceptance files. The 20 random downgraded rows per rule (seed 7) are in `tasks/t242_results_measure.md`.
  **r3c (26 Nov 2026, T-242):** Eagle's non-author review of r3b failed on two structural defects (`D1` `'Year ended'`
  on a non-year-end date, e.g. `APOLLOIN` p6->p7 and `AGL` p3 `30 Jun`; `D2` `'Quarter ended'` on an annual column
  sharing the same end date, e.g. `AGL` p3 `31 Mar 2026` carried from p2 and `ASITCFIN` p14 `31 .03.2026` carried
  from p13). `_results_duration_dates_scan` / `_results_duration_dates` / `_results_period_reason` now enforce: (1) an
  end date printed in more than one column of the header block or top header lines (on the current or carrying page) is
  marked ambiguous, never carried across pages and never filled by date key (only rows already carrying a duration keep
  it); (2) `header_block` checks complete prefix matching (`Year to Date` and `"Quarter and Year ended"` never collapse
  to a single `"year"`), and `len(groups) == 1` only fills when all header dates share the same `(day, month)` and none
  are duplicated; (3) `'Year ended'` is only filled on 31 March (`_results_is_fiscal_year_end`) unless the header block
  binds `'year'` 1-to-1 to an exact single unique column (never from statement titles, `head_matches`, `Year to date`,
  multi-column splitting, or previous-page carry); (4) `RESULTS_DATE_TOKEN_PAT` / `_results_date_key` handle spaced
  dot/ordinal dates (`31 .03.2026`, `31 st March, 2026`, `September 30,2026`) and validate day/month bounds; (5)
  non-flow stock rows are spared by `_results_period_reason` (`if not is_flow: return ""`), and refused flow rows keep
  their printed period without a duration (`unverified`, `results_period_duration_missing`).
  **r3d (26 Nov 2026, T-242):** One-label / two-values / one-date residue fix in `reality_engine/v2/observations.py`
  (`_results_ordered_header_columns`, `_results_period_date_and_dur`, `_results_row_token_slices`,
  `_results_resolve_residue_periods`, wired into `apply_results_row_gates`). When rows on one page sharing normalized
  `(printed_label, basis, segment, date_key)` carry >=2 distinct numeric values with the same duration word (including
  reader-written `'Quarter ended <date>'`) or no duration word: (1) `_results_ordered_header_columns` pairs the page
  header block (or inline 1-to-1 column headers) into an ordered `[(date_key, duration), ...]` list; (2)
  `_results_row_token_slices` scans column values/dashes (`-`) printed after `printed_label` up to the next label and
  matches the row's printed value uniquely by column index -> rewrites `period` (`_results_duration_label(dur) +
  bare_date`) and sets `period_source='column_position'`; (3) if the header cannot pair cleanly, token count != column
  count, the value matches multiple/zero columns, or `column[idx]` disagrees on date -> strips any reader-written
  duration back to the bare printed date, clears `period_source`, marks `unverified`
  (`results_period_duration_ambiguous: <label> prints <n> values for <date>`). Pages with one value per date per label
  (and mixed-duration keep cases) stay untouched. Added synthetic tests in `reality_engine/tests/test_results_gates.py`
  and read-only measurement helper `reality_engine/scripts/results_r3d_residue.py` (`--db` copy check + `--recheck`
  pending reviewer run).
  **r3d2 (27 Nov 2026, T-242):** the residue group key also carries `measure`, so the rule fires only when ONE measure
  prints two or more distinct values for one date under one label; another measure sharing the label (`Total` on a
  balance sheet, `b. Services` in a segment table) is a different line and keeps its own period and status. The eight
  graded-R rows -- ASARFI 48901, AAVAS 8962, BBTCL 3906, AKSHOPTFBR 11178/11185, AMITSEC 37761, AEONXDIGI 26019,
  AVONMORE 94458 -- keep their base period and `verified`; `results_r3d_residue.py` groups by measure too.
  **r3e (26 Nov 2026, T-242):** results ckpt_0002 graded 50 R / 4 P / 5 W / 1 J; Eagle's fix note names five
  structural causes, each now a rule in `apply_results_row_gates` (never per company; rows end unverified, never
  deleted): (a) a component line printed under a `<subject> comprise(s) / consist(s) of / include(s)` heading keeps
  the heading's measure family (`RESULTS_COMPRISE_HEAD_RE`, `_results_component_family_reason`: ASTRONMULT p4
  `Current Account` `other_bank_balances` -> `cash_and_cash_equivalents`), and a component whose value repeats the
  block's printed total -- its own `Total` row or the group's "at the end of the period" line -- is `unverified`
  (`results_component_is_total`: APMIN p5 stored the prior-period total 10 for the Current/Cash-Credit component);
  (b) `_results_cash_flow_reason` also remaps when a cash-flow statement's title line stands above the row on the
  page or among the last 12 lines of the page before (`RESULTS_CF_TITLE_LINE_RE`, `_results_cf_title_before`,
  `_results_cf_title_in_tail`): a P&L flow measure there is the statement's line (`Interest Received` ->
  `NEW:interest_received_cash_flow`, ARCHIDPLY p7); (c) a balance-sheet stock (`RESULTS_STOCK_MEASURES`: the
  dictionary's balance-sheet/debt/tax/working-capital nodes plus `non_controlling_interest`) never takes the flow
  duration a script filled from another statement (`_results_stock_duration_reason`: a `column_header`/
  `column_position` duration on a balance-sheet page becomes the printed `As at <date>`
  (`_results_printed_as_at`), else the bare date unverified; AMIC p14 `Half year ended 31.03.2026` ->
  `As at 31.03.2026`); (d) a note sentence naming another entity as a subsidiary/associate scopes the row to that
  entity and unverifies it (`_results_note_entity_reason`: ALANKIT p7 `Face value Rs. 10` of `Alankit Imaginations
  Limited`, not the company's Re 1); (e) `results_junk_reason` quarantines an ordinal `value_text` (`33rd` never 33
  lakh; BLUECOAST p1). Measured on a scratch pass over the r3d baseline copy (`.tmp/r3e_base.db`, 5,176 pages, 141,936
  rows, 31,749 verified before; no model, no fetch): `results_component_family` 14 rows (0 verified lost),
  `results_component_is_total` 2 (1), `results_cash_flow_measure` 1,103 (267), `results_stock_duration` 36 (3 lost, 33
  `As at` rewrites), `results_note_entity` 53 (14), ordinal 29 (4 quarantined) - 289 r3e-attributable verified
  downgrades, 0.91% of 31,749, no rule over the 3% stop bar; 0 r3e-attributable graded-R status change (the eight R
  downgrades the pass shows are the already-merged r3d residue rule, whose `--recheck` reviewer run is pending). The
  seeded 20-row samples per rule (seed 7, page text read for each) are in `tasks/t242_results_measure.md`: 14/14, 2/2,
  17/20, 20/20, 18/20 and 20/20 right. Tests: 8 new in `reality_engine/tests/test_results_gates.py`
  (56 pass; 177 `test_observations`, 42 `test_ar_sections`, 37 `test_deck_guards`). `test_results_gates.py`,
  `test_ar_sections.py` and `test_deck_guards.py` now shadow pytest's `tmp_path` with the repo's writable `.tmp`
  fixture (the sandbox basetemp root `.tmp/pytest-of-<user>` is ACL-locked, as `test_observations.py` already did).
  **r3f (27 Nov 2026, T-242):** results ckpt_0003 (49R/3P/8W/0J) and ckpt_0004 (48R/4P/8W/0J) fix notes; seven
  script-only rules in `apply_results_row_gates` (no model, no fetch, rows end unverified/quarantined, never
  deleted): (a) `_results_ocr_value_reason` repairs an OCR value from its `value_text`: a bracket pair prints a
  negative (`{171.56)` -> -171.56 ALOKINDS, `(25.00}` ABFRL) and one space inside the digits is the printed decimal
  point (`(2 69)` -> -2.69 ATGL, `3, 221 59` -> 3221.59 AEQUS); a comma group that is not 3 digits (`22, 2025`) or a
  four-digit tail (`31, 2026`) is a date fragment and never joins; `_results_garbled_value_reason` quarantines
  non-digit junk inside the number (`-2,1::!.J.:?.9` ARSSINFRA); (b) `_results_in_cf_section` extends the cash-flow
  remap to a row under any printed `Cash flows from operating/investing/financing activities` heading, but only for
  a balance-sheet measure or `exceptional_items`, so ordinary P&L flow adjustments keep their measure
  (`Issue of equity shares` APTUS -> `NEW:issue_of_equity_shares_..._cash_flow`; `Extraordinary items` AZADIND ->
  `NEW:extraordinary_items_cash_flow`); a printed `Components of Cash & Cash Equivalents` note stops the section,
  and opening/closing cash balances plus `capex` keep their measure; `RESULTS_GENERIC_TWINS` maps a generic
  `Provisions` under a Non-current heading to `long_term_provisions` (AAYUSH p17); `_results_pnl_charge_reason`
  unverifies a balance-sheet measure whose label says it is charged to the P&L (`provisions` 4,131 crore,
  BANDHANBNK); (c) `_results_change_not_balance_reason` sets `value_kind='change'` and unverifies a stock measure
  labelled `increased/decreased/rose/declined by` (HDFCAMC DTL 69.75 crore); (d) `_results_share_count_reason`: in a
  share-capital table with `Number`/`Amount` columns, a value in the Number column under a share-class heading keeps
  the page's printed scale (1e5 for `Amount in Lacs`) and becomes a count measure
  (`NEW:preference_shares_outstanding`, ATMAIND 2.50 lakh preference shares); (e) `_results_column_period_reason`
  takes a segment table value's own printed column date and duration (`_results_ordered_columns`,
  `_results_ocr_dates` reads OCR day suffixes `31t`/`315t`, one group word over its dates and an interleaved
  half-year+year block; partial dates, duplicate date columns and mixed-duration tables abstain): AEQUS
  `Aerospace` 3,039.54 -> `Quarter ended March 31, 2026`, BHARATROHAN 3,292.44 -> `Half year ended 30th September,
  2025`; `_results_geography_row_reason` sets `segment` and unverifies a place-name row of a `Geographical
  information` table (ARTEMISMED `India` 1,02,038.47); (f) `_results_own_statement_heading` lets the current page's
  own company name + statement title override a previous page's `... Limited Review Report` false entity
  (ASTRONMULT p2 `subsidiary` -> `company`). Measured by a per-row gate pass over the six graded packs
  (`results_ckpt1`, `results_grade_r2`, `results_grade_r3c`, `results_ckpt2`, `results_ckpt3`, `results_ckpt4`;
  base copy of `C:/RealityEngine/t242/results_r3d/base.db`): 18 rows change, every one named in its fix note,
  **0 graded-R changes**; all 14 named ckpt3/ckpt4 W rows change as intended (two extra named rows, ADHBHUTIN and
  APTUS's duration fill, are the already-merged r3e rule). Seed-7 measurement over 200 store pages (5,176
  observation pages sampled): rule hits and judged precision -- OCR 13/13, garbled 0 (pack row + counter test),
  measure section 112 hits / 20 judged all right (the lane includes the already-merged r3e cash-flow rules; r3f adds
  the balance-sheet/exceptional subset), change 1/1, share-count 0 (pack row + counter test),
  segment-column/geography 0 after the guards (pack rows + counter test; a partial/duplicate-date table abstains),
  own scope 0 (pack row + counter test). The full `--recheck` of the baseline copy did not finish inside the
  sandbox's 10-minute per-call cap (two runs were left ~25 min in, and the `--only` selector over the packs' 264
  documents / 35 pages also exceeded 20 min), so the full recheck is still owed; the numbers above are the same
  `apply_results_row_gates` path. Tests: `reality_engine/tests/test_results_gates.py` 72 pass (7 new), 177
  `test_observations`, 42 `test_ar_sections`, 37 `test_deck_guards`.
  **r3g (27 Nov 2026, T-242):** results ckpt_0005 (`D:/RealityEngine/hy4_out/obs_results_fy27.db.audit/ckpt_0005.fix.md`,
  45R/4P/11W/0J; pack `C:/RealityEngine/t242/results_ckpt5/pack.jsonl`) failed on five structural kinds, each now gated
  in `apply_results_row_gates` (`reality_engine/v2/observations.py`; no model, no fetch, rows end
  unverified/quarantined or with the sectioned measure, never deleted): (1) `RESULTS_SECTIONED_TWINS` +
  `_results_current_mismatch_reason` (`_results_bs_line_matches` handles OCR-split `(v)\nLoans` labels and value
  disambiguation; `_results_bs_side_has_both_and_single` keeps bare measures like `#29 ARUNAHTEL` `(i) Borrowings` when
  both sections of that side are printed and the item appears only in one, plus `Total ...` rows): bare BS totals under
  `Non-current`/`Current`/`Long-term`/`Short-term` map to their dictionary twin (`#9 ALKYLAMINE` `loans` ->
  `short_term_loans_and_advances`, `#41 AEONXDIGI` `provisions` -> `long_term_provisions`) or keep the section in
  `segment` and go `unverified` (`#23 ABFRL` `deposits`, `#40 ADJIA` `Short Term Borrowings`, `#53 BANSALWIRE`
  `lease_liabilities`); (2) `_results_component_not_total_reason` extends r3e beyond `comprise` headings so a component
  line under a PPE/gross-block schedule with a printed `Total` (`#6 ATHARVA` `Furniture & Fixtures` -> not `gross_block`),
  a single working-capital movement line (`#43 APTUS` `Increase in Provisions` -> not `changes_in_working_capital`), or
  an OCI sub-line (`#48 AJANTPHARM` `Items that will not be reclassified...` -> not `other_comprehensive_income`) goes
  `unverified`, while printed `Total` / `Gross Block` / `Movements in working capital` / OCI total lines keep theirs;
  (3) `_results_audit_note_scope_reason` scopes a figure inside an auditor's paragraph about a subsidiary/JV (`Group's
  share of total assets`, `financial statements of <subsidiary> ... reflect ...`) from `company` to
  `subsidiary`/`associate` and `unverified`, sparing `count.*` counts (`#5 ATIL` `2182.21` -> `subsidiary`/`unverified`,
  `#28 ASTEC` untouched); (4) `RESULTS_STATUTE_THRESHOLD_RE` in `results_junk_reason` quarantines statutory limit/threshold
  percents (`not more than 10% of the total capital and free reserves`, `#27 ADVENZYMES`), even on `shareholding_pct`;
  (5) `RESULTS_CF_MOVEMENT_START_RE` in `_results_change_not_balance_reason` and `RESULTS_CASH_FLOW_LINE_RE` prevent
  cash-flow lines starting `Change in` / `(Increase)/decrease in` / `Movement in` from keeping a balance measure,
  setting `value_kind='change'` and `unverified` (`#39 ARENTERP` `Change in other bank balance` ->
  `NEW:..._cash_flow`, `value_kind='change'`, `unverified`). Measured on a `.tmp/obs_results_fy27.db` sqlite3-backup copy:
  0/45 graded-R changes on `ckpt_0005` and all 11/11 W rows fixed; on 200 seeded results rows (seed 7), rule 1 changed 4
  (4/4 right) and rules 2-5 changed 0; on 10,000 seeded results rows (seed 7), rule 1 changed 277 (10/10 judged right),
  rule 2 changed 15 (10/10 right), rule 3 changed 13 (10/10 right), rule 4 changed 0 (1/1 across 266 `%` limit
  candidates in the full DB), rule 5 changed 7 (7/7 right). Full `--recheck` deferred until after T-245 stop. Tests:
  `reality_engine/tests/test_results_gates.py` 77 pass (5 new), `test_observations.py` 177, `test_ar_sections.py` 42,
  `test_deck_guards.py` 37.
  **r3h (5 Dec 2026, T-242):** r3g broke two graded-right rows on the 5 Dec selector
  (`C:/RealityEngine/t242/t233_r3g_r9b/sel_results.json`) and demoted 150 rows that main verified. r3h narrows the
  five rules so **no verified row is demoted without a page-visible defect**: (1) `_results_current_mismatch_reason`
  still maps a bare BS line to its dictionary twin (`loans` -> `short_term_loans_and_advances`, `provisions` ->
  `long_term_provisions`) but with no twin the section is metadata in `segment`, set only for a bare measure when the
  page prints both sides of that statement and the noun is not exclusive to one; the row keeps `verified`
  (`_results_bs_side_sections` replaces `_results_bs_side_has_both_and_single`); a single-side page leaves
  `segment=''` (results_pilot_r5#28 AADIIND `Borrowings`). (2) `_results_component_not_total_reason` keeps the
  PPE/gross-block and OCI component demotions but a `changes_in_working_capital` line is not a block total and stays
  verified (results_pilot#22 BBTCL). (3) `_results_audit_note_scope_reason` sets `subsidiary`/`associate` (metadata,
  status kept); `gate_not_company` then holds an unnamed JV/associate figure unverified by its long-standing
  invariant (4 ASTRAL rows), while an auditor-note `total_assets` of a named subsidiary stays verified with
  `entity_scope='subsidiary'`. (4) The statute threshold stays. (5) r3g's CF-movement extension is reverted:
  `RESULTS_CF_MOVEMENT_START_RE` and the `changes?|movements? in` branch of `RESULTS_CASH_FLOW_LINE_RE` are
  removed, so `Change in ...` / `Movement in ...` lines keep main's measure and status; the r3f `... by ...` cue
  rule still applies. On the 5 Dec selector (487 pages / 15,357 rows, `--stores-root
  D:/RealityEngine/tg_build/universe_fy27`): r3h vs the main-code control on the same sqlite3-backup baseline has
  47 measure, 261 segment and 12 entity_scope differences, **0 period**, **0 basis**, and 18 status differences
  (14 current-`Provisions` rows main had demoted now verified; the 4 ASTRAL JV-share rows re-scoped and held
  unverified by `gate_not_company`). `python -m reality_engine.scripts.regress observations --db r3h.db --baseline
  main.db` prints **`GATE: pass - nothing that was right is wrong now`** (0 newly broken; 31 broken before on the
  main baseline). Tests: `test_results_gates.py` 78 pass, `test_observations.py` 177, `test_regress.py` 19, `test_golden_from_grades.py` 7 (281 total).
  **r3h, two rounds merged (5 Dec 2026, pc/main into main, T-253):** the PC ran its own r3h on 4 Dec (Wolf, `abe5e5ca`:
  five wrong r3g downgrades from a 1,500-page review). The laptop r3h above (golden-gated, 0 newly broken) governs
  where the two disagree; the PC fixes that do not contradict it are kept: `RESULTS_PPE_TOTAL_LABEL_RE` accepts
  `Fixed Assets` as the PPE line (BANKBARODA p15, AASHKA p9 stay verified); `AR_T_CUR_NOISE_RE` strips period headers
  (`Current Quarter`, `Current Half Year`, `Current six months`) so `_ar_text_polarity` never reads a column header as
  the current section (this also applies to AR rows); `_results_audit_note_scope_reason` scopes by
  `_results_audit_nearest_entity` (the entity word in the figure's own sentence, else the nearest in the window; an
  audit firm's `& Associates` ignored), so a branch auditor's figure stays `company` (BHEL p9) and `1 Associate and 4
  Joint Ventures` before a later subsidiary sentence is `associate` (ANSALBU p14), with the status kept. Dropped as
  superseded by the laptop r3h: the PC's working-capital total label rule (no working-capital line is demoted at
  all), `_results_cf_change_label` and the CF-movement `value_kind='change'` rule (r3g's CF-movement extension stays
  reverted), and the always-`unverified` sectioned BS line. The PC r3h tests kept are adapted to those decisions
  (`test_r3h_fixed_assets_...`, `..._changes_in_operating_assets_...`, `..._changes_in_inside_note_prose_...`,
  `..._a_current_quarter_column_header_...`, `..._branch_auditor_figure_...`): `test_results_gates.py` 84 pass. Not yet
  re-measured on the 487-page selector with `regress` after the merge: owed before the next full recheck.

- **AR row gates: non-figures and outside entities (T-242, 25 Nov 2026, Wolf).** AR bulk ckpt_0001 failed 51/5/1/3 (Sonnet x2; W+J 6.7%): a GRI index page number, a clause '(1)', the 3 of 'in the past 3 years', and an industry 2030 projection were verified. `apply_ar_row_gates` now marks a verified AR number unverified when its measure names a reference number (`AR_REFERENCE_MEASURE_RE`: page_ref, clause, note/section/regulation/reference number, serial no) -> `ar_not_a_figure`; when the value only repeats its label's duration ('past/last N years', `_label_duration_echo`) -> `ar_not_a_figure`; or when the row's entity_scope is industry, country or peer (`AR_OUTSIDE_SCOPES`; customer left alone) -> `ar_outside_entity`. Rows stay served, labelled. On obs_ar_fy27.db: 39 + 259 of 11,086 verified (2.7%); a 14-row sample of the outside rows were all outside figures (IMF growth, repo rate, industry output). Test `test_ar_ckpt_0001_non_figures_and_outside_entities_are_unverified` (keeps a portfolio fee, a customer split and a 3-year dividend total). `--recheck --stores-root` in `reality_engine/v2/observations.py` now loads every `cNN/cNN.db` under the root (like `--reparse`, instead of `seed_stores`'s default 5-store `--sample`) and `recheck_db` counts skipped pages in `stats['no_store']`, so rechecking an AR DB reaches every store and applies `apply_ar_row_gates` (`test_recheck_db_applies_ar_row_gates_to_verified_ar_rows`, `test_recheck_cli_stores_root_scans_every_store_beyond_default_sample`). `_label_duration_echo` also catches `'N years (immediately) preceding/before/prior/ago'` and `'period of N years'` (digits or number words across `printed_label`, `period`, `measure`), and `_is_target_year` marks a verified whole year 1990-2100 with no unit (or unit `'year'`) and a `target`/`by`/`goal`/`net zero`/`year` cue in `printed_label` or `measure` as `ar_not_a_figure` while keeping 2040 counts/money with their units (`test_ar_duration_echo_variants_and_target_year_are_unverified`).
- **AR row gates: ckpt_0002 periods, date values, prose consolidated basis, consolidated subsidiary scope (T-242, 25 Nov 2026, `reality_engine/v2/observations.py`).** AR bulk ckpt_0002 failed 53/3/3/1 (W+J 6.7%). Four script-only rules added inside `apply_ar_row_gates` (plus `recheck_db` deleting dropped rows, AR prompt fingerprint unchanged at `48d75aa69de7`): (1) `ar_report_fy` / `_parse_ar_fy_spec` extracts the AR's fiscal period from explicit `year ended <date>` headers on pages 1-10 (e.g. `ABB` -> `'CY2025'`, `ACCELYA` -> `'Year ended 30 June 2026'`) or split years (`2025-26`, `2025-2026`, `FY26`, `FY 2025-26`) on title/cover/page heads, leaving bare single-year titles (e.g. `AMBALALSA`) empty; `_ar_period_reason` resolves relative AR periods accordingly (`'FY2025-26'`/`'31 March 2026'`/`'1 April 2025'`/`'FY2024-25'` for March year-ends, `'CY2025'`/`'31 December 2025'`/`'1 January 2025'`/`'CY2024'` for December year-ends, `'Year ended DD Month YYYY'`/`'1 <NextMonth> YYYY-1'` for other non-March year-ends) with `period_source='ar_report_year'` and keeps status, leaves bare single-year ARs and non-calendar phrases untouched (never `period_no_year`), and marks `unverified` (`period_not_printed`) when an explicit year/FY is printed on neither the page nor the previous page (`#46 AFSL` `'December 2019'`, `#49 63MOONS` `'March 2022'`); (2) `_is_ar_date_value` drops (`junk`) any AR number row whose `value_text` parses as a calendar date (`Month DD, YYYY`, `DD Month YYYY`, `Month YYYY`, `dd.mm.yyyy`, `dd/mm/yyyy`, `yyyy-mm-dd`, e.g. `#13 ARL` `'December 01, 2026'`), whatever the measure; (3) `basis='consolidated'` set from running prose or `'the Group'` without a heading/table-title line (`_ar_has_consolidated_heading`, `_ar_is_consolidated_heading_line`) or `page_heading`/`previous_page_heading` `basis_source` is cleared (`#39 5PAISA`); (4) `entity_scope='subsidiary'` on plain consolidated items under a Consolidated/Group first-300-char heading (`AR_CONS_GROUP_HEAD_RE`) resets to `'company'` (`#21 BALKRISIND`), keeping Schedule III `'Additional Information'`/`'share in net assets'` tables, NCI/stake/associate/JV/`'held ...% in'` labels, and proper company names (`_ar_keep_subsidiary_scope`). Measured in-process via `apply_ar_row_gates` over all 88,522 rows (21,917 verified) of a `.tmp` SQLite backup of `obs_ar_fy27.db` (655 AR docs, `C:/RealityEngine/tg_build/universe_fy27`, `company=""` matching `recheck_db`): Rule 1a `period_not_printed` = 63 (63 verified, 0.29%); Rule 1b `ar_report_year` resolved = 1,573 (816 verified, `#34 AIAENG` -> `'31 March 2026'`), `period_no_year` = 0; non-March ARs resolved = `ABB` (`CY2025`, 8 rows) and `ACCELYA` (`Year ended 30 June 2026`, 1 row), bare single-year `AMBALALSA` left untouched; Rule 2 = 636 dropped (124 verified); Rule 3 = 2,012 basis cleared (413 verified); Rule 4 = 663 scope reset (93 verified). Evidence rows: `#13` dropped, `#46`/`#49` unverified, `#34` resolved to `'31 March 2026'` verified, `#21` scope->`company`, `#25` kept verified (`'01 April 2025'`), `#39` basis cleared. Graded R checks: 0/53 status changes in `ar_grade_ckpt2` (3 rows `#5`/`#12`/`#15` keep `verified`, Rule 3 clears prose `basis`); in `ar_grade_fresh2` (57 R rows), `#24 BHANDARI` stays `verified` (`'FY2025-26'`, `period_source='ar_report_year'`) and only pre-existing ckpt_0001 `#54 ALANSCOTT` (`entity_scope='country'`) changes status (0 of our rules). Tests in `reality_engine/tests/test_ar_sections.py` (including Jan-Dec `CY2025`, bare single-year title unchanged, split-year title, and Oct-Sep non-March year-end; 239 passed across `test_v2_guards.py`, `test_ar_sections.py`, `test_deck_guards.py`, `test_observations.py`).
- **AR row gates: ckpt_0002 re-grade heading basis, subset-as-total, flow-vs-stock, current mismatch, unnamed subsidiary (T-242, 25 Nov 2026, `reality_engine/v2/observations.py`).** AR ckpt_0002 re-grade failed 49/2/9/0 (DeepSeek `b1d5bbf2`). Five script-only gates added in `apply_ar_row_gates` (prompt fingerprint unchanged at `48d75aa69de7`): (1) `AR_HEADING_BASIS_RE` and `AR_HEADING_CONSOLIDATED_RE` match `'Notes annexed to and forming part of the Consolidated/Standalone Financial Statements'` and set `basis_source='page_heading'` when `stated_basis == basis` (`#14 ASIANHOTNR` p184 keeps `consolidated`); (2) `_ar_subset_as_total_reason` marks headline totals (`revenue_from_operations`, `trade_payables`, `trade_receivables`, `borrowings*`, `preference_share_capital`, `equity_share_capital`, `total_*`, anchoring `_share$` and skipping `product` already in the measure name) `unverified` (`ar_subset_as_total`) when `printed_label` lacks the head noun (`AR_HEADLINE_HEAD_NOUNS`) or carries MSME / `'of which'` / `'others'` / segment / product / `'class'` / `'series'` / per-share-denomination qualifiers (`#18 BEMHY`, `#37 ABFRL`, `#46 BANSWRAS`); (3) `_ar_flow_as_stock_reason` marks balance measures `unverified` (`ar_flow_as_stock`) when `printed_label`/`series_title`/`group_path`/`printed_axis` or the section heading above holds `'made during the year'`, `'additions'`, `'purchased during'`, `'sold during'`, or `'redeemed during'`, sparing `'As at ...'` closing lines and flow measures (`_capitalised`, `_reductions`, `_additions`, `_adjustments`, `_deductions`; `#36 ARVSMART`); (4) `_ar_current_mismatch_reason` marks `unverified` (`ar_current_mismatch`) when measure polarity and printed `non-current`/`long-term` vs `current` disagree, sparing `'Current maturities of long-term debt'` (`#48 BHARTIARTL`); (5) unnamed `entity_scope='subsidiary'` rows keep `subsidiary` on related-party/AOC-1/`'Associates and Joint Ventures'`/`'Transactions with subsidiary'`/JV/group-structure/RSU tables or named entities (`AR_SUBSIDIARY_NAME_RE`, adding `SpA`, `S.A.`, `AG`, `PLC`, `Pte`, `LLC`, `Co.`, `Corp`, `SA`, `NV`, `Kft`, `Sp. z o.o.`), reset to `entity_scope='company'` with `scope_source='no_subsidiary_named'` on shareholding/governance/AGM/Directors'-Board-Report/MD&A/BRSR/Sustainability/standalone pages (`_ar_doc_has_consolidated`, `_ar_is_company_section_scope`; `#57 BHEL`), and otherwise go `unverified` (`ar_subsidiary_unnamed`, `#40 BHARATWIRE`). Measured across all 21,567 verified number rows of a `.tmp` copy of `C:/RealityEngine/t242/ar_recheck/ar_r2.db` (`REALITY_RAW_FETCH=0`): Rule 1 = 25 (`0.12%`), Rule 2 = 391 (`1.81%`), Rule 3 = 26 (`0.12%`), Rule 4 = 0 (`0.00%`), Rule 5(a) keep = 1,348 (`6.25%`), Rule 5(b) company = 535 (`2.48%`), Rule 5(c) `ar_subsidiary_unnamed` = 184 (`0.85%`, under 3%), with 0 graded R rows changed in `regrade_ar_ckpt2/pack.jsonl` (`#25 BORORENEW` kept). Tests in `reality_engine/tests/test_ar_sections.py` (`test_ar_ckpt2_regrade_row_gates_and_negatives`).
- **AR/deck r4 gates: JV/associate scope from the page, subsidiary/parent backing, junk ordinals, untied deck values (T-242, 26 Nov 2026, `reality_engine/v2/observations.py`).** The AR `ar_r3` fresh grade failed 45R/8P/5W/2J (`C:/RealityEngine/t242/ar_grade_r3/fix.md`) and deck ckpt-4 carried 2 W (`decks_wide_ckpt0004`). Script-only rules, prompt fingerprints unchanged (AR `48d75aa69de7`, deck `ea5e621d2826`): (1) `SCOPES` gains `jv`/`associate` (and `canonical_scope` maps `joint venture`/`associates`, so the reply vocabulary accepts them), `_ar_jv_scope` reads a JV/associate heading on the page (or a heading in the previous page's last 700 characters only) and sets that scope, and a jv/associate row never verifies unless `printed_label`/`segment` names the entity (`ar_jv_unnamed`, `AR_ENTITY_NAME_RE`) — except the company's own equity-method lines (`AR_EQUITY_METHOD_LABEL_RE`: `Investment in joint ventures`, `Share of profit of associates`, `Quoted market value of investment`, `Extent of holding`, `Number of shares held`); `gate_not_company` holds an unnamed jv/associate row unverified too (`#11 BLIL` p174, `#31 ATGL` p283). (2) `parent` scope with no printed parent/holding-company cue (`_ar_parent_backed`, `AR_PARENT_CUE_RE`) resets to `company` and stays unverified (`scope_unbacked`, `#15 BHATEXT` p91), and a bare acronym in the label (`NSDL`) counts as a subsidiary name only when the page prints a subsidiary/associate table (`#17 ABFRL` p149). (3) a `% of holding` measure (`AR_STAKE_MEASURE_RE`) under a subsidiaries table (`AR_SUBSIDIARY_TITLE_RE`) is the group's own figure -> `company` (`#10 APOLLOHOSP` p163). (4) `junk_ordinal_reason` drops (no row) an annual-report/AGM edition ordinal, a celebration slogan (`Celebrating 40 years`) and an appointment-term echo (`consecutive term of five (5) years`), on AR and deck (`#41 ABSLAMC`, `#57 ASMS`, deck `#51`); `recheck_db` deletes a dropped deck row (`deck_dropped`). (5) `deck_untied_reason` marks unverified (`deck_untied_value`) a chart bar with no label/axis/group whose series title names no measure (deck `#11 ASIANPAINT` p26) and a matrix cell whose only label is a *different* period (deck `#56 ANGELONE` p14). Measured on read-only copies (`.tmp/measure/measure_r4.json`, seed 7): AR 505 of 20,620 verified rows (2.45%; 298 status changes = 1.45%), deck 42 of 66,542 (0.06%, 7 status); 0 graded-R rows touched in `ar_grade_r3`, `decks_wide_ckpt4` or `audit_deck1`, and every graded W/J row is hit by its intended rule. Tests: `test_ar_jv_scope_comes_from_the_page_and_an_unnamed_jv_figure_never_verifies`, `test_ar_parent_scope_without_a_printed_parent_is_unbacked`, `test_ar_subsidiary_holding_pct_in_a_subsidiaries_table_is_the_company_s_own_figure`, `test_ar_junk_ordinals_are_dropped_not_served`, `test_deck_unlabelled_chart_bar_is_untied_but_a_named_chart_title_ties_it`, `test_deck_matrix_cell_carrying_another_period_as_its_label_is_untied`, `test_deck_junk_slogan_edition_and_appointment_term_are_dropped`, `test_gate_not_company_holds_jv_and_associate_figures_unless_the_entity_is_named` (257 pass across `test_observations`, `test_ar_sections`, `test_deck_guards`, `test_results_gates`).
- **Deck junk gate: decorative slide-image numbers dropped (T-242 r5, 26 Nov 2026, `reality_engine/v2/observations.py`).** The OCR grade of `obs_decks_wide.db` (`C:/RealityEngine/t242/ocr_grade1/fix.md`, 17R/12P/1W/30J) found every J row unverified and every verified row R: a card/section/page serial, a digit of the slide title's own period, an establishment year/foundation ordinal, a standard/model/id code, or a digit inside a brand token, read from an image-only slide. `junk_ordinal_reason(row, deck=True)` now also calls `deck_junk_reason` (the AR row gates keep the default `deck=False`): (1) a 1-2 digit value under a section/slide/page/divider/card/pillar/index measure with no period -> `junk_deck_serial` (#31 33 41 48 51 53 57); (2) a `deck_date_value`/period-only `value_text` whose digits are the value (`Q1FY27` -> 1, `FY27` -> 27, `Mar 2027` -> 2027), or a lone 1-4 digit repeating the label/axis period token (`Q4` -> 4, `FY26` -> 26) -> `junk_deck_period_digit` (#40 43 46 54 59); (3) an 1800-2100 year or `119th` ordinal next to `Estd/Since/Founded/Foundation` (or a foundation/establishment measure) with no unit -> `junk_deck_establishment` (#44 58 60); (4) a standard/model/id code carrying the value (`ISO 13485:2016`, `ISO 27001`, `M6`, `C5`, `Ne 40`, `Select 200`, `IN2212110001`) or a `20mg` product strength -> `junk_deck_code`/`junk_deck_brand_digit` (#35 49); (5) a lower-case brand token (`5paisa` -> 5) -> `junk_deck_brand_digit` (#38). A row with a real unit family or a business label is never caught, and money/scale suffixes (`Rs 618cr`, `12bps`, `10bn`, `13.45 MM`) and period tokens (`H1`, `FY26`, `Q4`) are exempt. Applied to every deck row (OCR or text layer); `apply_deck_row_gates` drops it in a build and `recheck_db` deletes it (`deck_dropped`). Measured on a copy of `D:/RealityEngine/hy4_out/obs_decks_wide.db` (156,327 rows): 2,798 dropped (1.8%), 585 of the 4,054 `text_source='ocr'` rows (14.4%); 0 of the 118 graded-R rows of `ocr_grade1` + `decks_wide_ckpt4` + `audit_deck1` hit, 27 of the 30 `ocr_grade1` J rows dropped — the 3 kept are the mock-UI/product-photo rows (#15 39 47), not a figure cue. Tests in `reality_engine/tests/test_deck_guards.py`: `test_deck_section_card_page_serials_are_dropped`, `test_deck_title_period_digits_are_dropped`, `test_deck_establishment_year_and_foundation_ordinal_are_dropped`, `test_deck_standard_model_and_id_codes_are_dropped`, `test_deck_brand_name_digit_is_dropped`, `test_deck_junk_rules_are_deck_only_and_keep_an_ar_row`, `test_ocr_grade1_rows_are_dropped_and_kept_rows_survive_in_build`.
- **Deck row gates r7: scope backing, growth basis words, quarter-vs-year period (T-242, 26 Nov 2026, `reality_engine/v2/observations.py`).** From the deck-wide surprise audit (`D:/RealityEngine/t242/grades/deckwide_surprise1_9e59caee.md`, 45R/8P/7W/0J; 3 real W: `#26 BAJFINANCE`, `#28 ANURAS`, `#25 BMW`), `apply_deck_row_gates` (given `company` and `deck_asof` via `apply_number_gates`, `process_page`, and `recheck_db`, which now also persists `segment`, `new_definition`, and `new_driver_node`) runs three structural gates: (1) `_deck_scope_update` keeps `subsidiary`/`parent` only when a different named entity heads the slide/series/group/line above (preserving named-subsidiary tables like `#12` `Bajaj Life`), resets unbacked or own-company/`Consolidated` headings to `company` (`#28 ANURAS`), and flips `company` -> `subsidiary` with `segment` set when a named subsidiary heads the slide/series (`#26 BAJFINANCE` `Bajaj Financial Securities`, status kept); (2) `_deck_growth_basis_update` maps `"H-o-H"`/`"HoH"`/`"half on half"` growth rows to `*_growth_hoh` (never `*_qoq`, `#26`), `"Q-o-Q"` -> `qoq`, and `"Y-o-Y"` -> `yoy`; (3) `_deck_period_quarter_update` replaces a bare FY period with `Q1..Q4 FYxx` when the figure's sentence/title or `deck_asof` resolves a `"during the quarter"`/`"this quarter"`/`"Q1|Q2|Q3|Q4"` cue (`#25 BMW`, sparing guidance/full-year figures like `#24 ADANIPORTS`), or marks `unverified` (`deck_quarter_not_fy`) when the quarter number is unresolved. Tests in `reality_engine/tests/test_deck_guards.py`: `test_deck_scope_backing_resets_own_statement_and_sets_named_subsidiary`, `test_deck_growth_basis_words_rewrite_hoh_qoq_yoy_and_keep_yoy`, `test_deck_quarter_cue_beats_bare_fy_and_keeps_full_year_fy27`.
- **Deck row gates r8: segment/subset qualifier vs slide total (T-242, 26 Nov 2026, `reality_engine/v2/observations.py`).** From the main-deck surprise audit (`D:/RealityEngine/t242/grades/deckfy27_surprise1_6428abac.md`, 50R/7P/3W/0J; P rows `#6 BANKBARODA` Retail*, `#36 BANKBARODA` Total Domestic, `#39 ICICIGI` excl. Motor-TP, `#59 APOLLOTYRE` Operating Highlights – India), `_deck_segment_update` in `apply_deck_row_gates` fills `segment` (keeping `status`) when an unsegmented total-measure row carries an exclusion (`excl.`/`excluding`/`ex-`, `_deck_excl_in`), a separator heading region/split qualifier (`Operating Highlights – India`), or a split/product/region qualifier (`Retail`, `Domestic`, product name via `_deck_split_in` / `_deck_broader_total`) alongside a differing broader `Global`/`Total`/`Consolidated` figure for the same measure on the slide/table; when a differing broader total or unreadable exclusion appears with no readable qualifier, the row goes `unverified` (`segment_unstated`), while `"Total"` rows and single-total slides keep `segment=''`. Tests in `reality_engine/tests/test_deck_guards.py`: `test_deck_segment_subset_fills_split_domestic_excl_and_heading_qualifiers`, `test_deck_segment_subset_keeps_single_total_and_total_rows`.
- **AR/deck junk gate r6: bare FY tokens and `N (word)` boilerplate counts dropped (T-242 r6, 26 Nov 2026, `reality_engine/v2/observations.py`).** The `ar_r4` regrade (`D:/RealityEngine/t242/grades/ar_r4_regrade_9aaab2a1.md`, 48R/9P/1W/2J) still found two junk rows verified: `#50 APOORVA` p.20 (`"i.e. from the Financial Year 2026-27"` stored as `2026.0` under `NEW:secretarial_audit_term_start`, `unit='Financial Year'`) and `#52 ABLBL` p.126 (`"All Editions - 1 (one) English language national daily newspaper"` stored as `1.0` under `NEW:newspaper_edition_count`, `unit='English language national daily newspaper'`). `junk_ordinal_reason(row, deck=..., page_text=...)` (called by `apply_ar_row_gates` and `apply_deck_row_gates`) now also calls `_junk_r6_reason`: on `NEW:` measures without a real unit (`_has_real_unit`, excluding pseudo-units like `Financial Year` and prose noun phrases), (a) a value equal to the first year of an `FY`/`Financial Year`/`F.Y.` `YYYY-YY`/`YYYY-YYYY` token at that row's position drops (`junk_fy_token`, sparing table column header values in `period`), and (b) a small integer 1–20 printed as `N (word-number)` in a statutory-notice/publication/appointment sentence (`newspaper`, `edition`, `term`, `years`, `members`, `quorum`, `publication`, `published`, `daily`) drops (`junk_boilerplate_count`). Rows with a real unit or a dictionary (non-`NEW:`) measure are never dropped. Test in `reality_engine/tests/test_ar_sections.py`: `test_ar_junk_r6_fy_tokens_and_boilerplate_counts_are_dropped_while_real_rows_survive`.
- **AR gates r5 & r6: subsets, related-party scope, bound subsidiary statements, column periods, authorised shares, wide tables, units (T-242, 26 Nov 2026, `reality_engine/v2/observations.py`).** From AR audit `ckpt_0003` (`D:/RealityEngine/hy4_out/obs_ar_fy27.db.audit/ckpt_0003.fix.md`, 37R/11P/12W/0J) and Eagle's r5 non-author review (`D:/RealityEngine/t242/grades/ar_r5_review_eagle.md`): (1) `_ar_subset_as_total_reason` adds `raw_material_cost` (`#21`), `capital_work_in_progress` (`#42`), `loans` under a table with `Total`/`Sub-total` (`#25`), single-currency slices (`#10` `USD` under `NEW:eefc_accounts`), and `'Grand Total'`/`'Other Equity'` mapped to one reserve (`#39`) -> `ar_subset_as_total`; (2) `_ar_is_own_issuance` / `_ar_keep_subsidiary_scope` / `_ar_rpt_relationship_and_category` reset a company's own issuance from `'subsidiary'` to `'company'` (`#5`), keep `'subsidiary'` in RPT notes only when the party's printed relationship category or nearest category heading above (`AR_RPT_HEAD_LINE_RE`, matching `'Subsidiaries, including:'` on `LT` `70.50`) does not contradict it, move counterparty-mis-scoped `'subsidiary'`/`'parent'` RPT rows with associates/JVs/other related parties (`#7`, `ACC`, `AGL`, `A2ZINFRA`, `ADVENTHTL`, `AFSL`) to `entity_scope='company'` (`customer=party`, `scope_source='rpt_not_subsidiary'`) while keeping valid company RPT transactions `'verified'` (never firing on rows already scoped `'company'`), and gate generic sale/purchase measures placed under another printed transaction category up to 400 lines above (`#3` `ar_rpt_category_mismatch`); (3) `_ar_other_entity_single_page`, `_ar_other_entity_in`, `_ar_company_is_holding`, `_ar_note_context`, and `_entity_key` normalize corporate suffixes (`Limited`/`Ltd`/`Pvt`/`Private`), case, and punctuation before comparing to `company`, reject salutation/guarantee/navigation headers (`7NR` `'to the members of 7NR Retail Limited'`), governance/CSR/board/auditor/AOC-1 pages (`AIAENG`, `ASIANTILES`), RPT/investment lists (`PERSISTENT`, `ASIANTILES`), and the company's own share-capital/equity pages (`AMBALALSA` `7,663.33`), firing `ar_other_entity` only under the other entity's own statement heading (`'<X> Balance Sheet'`, `'Financial Statements of <X>'`, or bound-statement banner/holding-company cue `#47` `GJS Hotels Limited`); (4) `_ar_period_from_text_column_reason` marks a period taken from a non-period column (`#43`) `unverified`; (5) `_ar_authorised_shares_update` rewrites `count.shares` under `'Authorised'` to `NEW:authorised_shares` (`#48`); (6) `_ar_wide_table_misaligned_reason` marks `>8`-column uneven tables `unverified` (`#59`); (7) `ar_scale_note` adds `hundreds`, facing-page/note fallback (`#19`, `#46`, `#14`). Targeted r6 measurement over all flagged r5 rows in `ar_r5/after.db`: `ar_rpt_not_subsidiary` 546/452 -> 0 downgraded (481 scopes fixed to `'company'`, 32 `AMBUJACEM` -> `ar_rpt_category_mismatch`, `LT` `'Subsidiaries, including:'` kept `'subsidiary'`), `ar_other_entity` 773/673 -> 46 flagged / 7 downgraded (all 7 are `AHLEAST` `GJS Hotels Limited`, 0/7 wrong), all 12 `ckpt_0003` W handled, 0/37 R changed. Tests in `reality_engine/tests/test_ar_row_guards.py`.
- **AR gates r7: named KMP payouts, possessive subsidiary scope, subset/duration/label-period/clock-time, inline currency scales, prose standalone, count/unlabelled units (T-242, 5 Dec 2026, `reality_engine/v2/observations.py`).** Fixes `t242/ar_grade_ckpt6` failures (`40/8/10/2`) under the T-233 scoped `--recheck` + `regress --baseline` gate (`observations.t242_ar.jsonl`): (1) `_ar_rpt_relationship_and_category` marks named KMP/director remuneration & sitting-fee disclosures (`NEW:director_sitting_fees`, `NEW:remuneration`, `NEW:sitting_fees`, `NEW:commission_to_directors_*`, sparing RPT balances like `NEW:related_party_balance`, `board_meetings_*`, `csr_*`, and auditor remuneration) as `unverified` (`ar_rpt_named_person`, `customer=label`; `#3 AUTOIND`, `#7 AUBANK`); (2) `_ar_possessive_subsidiary_abbr` + `_ar_is_company_section_scope` detect `<ABBR>'s Standalone financials` (`#36 BAJFINANCE` `BHFL`), assign `entity_scope='subsidiary'` + `segment=abbr`, clear `basis='standalone'`, and gate `ar_other_entity`; (3) `_ar_subset_as_total_reason` adds `other_financial_assets` / `other_(non_)current_financial_assets` (`#43 ACI`) and `count.outlets` `'comprising/including'` subset rows (`#29 AXISBANK`); (4) `junk_ordinal_reason` drops clock times (`HH:MM`, `junk_clock_time`; `#34 BALTE`), `_label_duration_echo` adds hyphenated durations (`2-hour`, `#13 ICICIGI`), and `_ar_period_from_text_column_reason` flags statement-date header mismatches when `period` appears in `printed_label` (`#42 ANTHEM`); (5) `SCALE_WORDS`, `AR_SCALE_NOTE_RE`, `AR_UNBRACKETED_SCALE_NOTE_RE`, and `AR_INLINE_CURRENCY_SCALE_RE` add `'00`/`'000` (`Hundreds` `100.0`, `#28 ANSINDUS`) and multi-mention inline currency scales (`#20 BEEZAASAN`) while blocking `AR_NOT_MONEY_CUE_RE` non-money ratios (`#40 AUTOINT`); (6) `AR_REL_PREV_FY_RE` handles `"the previous year"` (`#27 AMBIKCO`), `AR_PROSE_STANDALONE_RE`/`_ar_has_standalone_heading` clear prose-only `basis='standalone'` (`#38 ABLBL`), and `apply_ar_row_gates` gates money units on count measures (`#6 5PAISA`) and `NEW:unlabelled_*` rows (`#35 ABBOTINDIA`). Scoped recheck (`1,860` pages, `55,598` rows) against `main` baseline via `regress --baseline`: `GATE: pass` (`still_right: 98, newly_broken: 0, broken_before: 101, changed: 17, gone: 7`). Tests in `reality_engine/tests/test_ar_row_guards.py`.
- **AR gates r8: wide-table word-box alignment, non-money NEW scale abstention, current/facing-page-only AR scale, and deck_basis restricted off ARs (T-242, 5 Dec 2026, `reality_engine/v2/observations.py`).** Fixes all 7 newly-broken golden RIGHT rows from `ar_r4_scoped.db`: (1) `_ar_wide_header_columns`, `_ar_wide_table_row_aligned_by_words`, and `_ar_wide_table_misaligned_reason` (with `words` passed through `apply_ar_row_gates`, `apply_number_gates`, `reparse_db`, `process_page`, and `recheck_db`) exempt wide (>8 col) rows whose data cells each match the table's leaf header column count and x-positions (`BMWVENTLTD` p85 `Balance as at 31 March 2025`, `ckpt2#52`), ignore wrapped day-year lines (`31, 2026` after month names) in the text fallback (`ANANDRATHI` p215, `ckpt2#37`), and retarget `test_w59` in `reality_engine/tests/test_ar_row_guards.py` to misaligned `Add : Additions`; (2) `AR_NOT_MONEY_CUE_RE`, `AR_NON_MONEY_DURATION_RE`, and `apply_ar_row_gates` abstain from money-scale propagation on `NEW:` measures with non-money cues (`life`, `gearing`, `ratio`, `tenure`, `percentage`, `conversion_period`, etc.) even when `ar_measure_family` resolves `new_driver_node` to `'money'` (`INDIGO` p231 `ckpt2#42`, `ASRL` p104 `ckpt2#58`), while `_ar_note_context` drops multi-page `note_fallback` scale propagation beyond current and facing (`page - 1`) pages (`AMWILL` p129 `fresh#26`, eliminating 230 spurious unit propagations); (3) `recheck_db`, `reparse_db`, `process_page`, `_ar_has_consolidated_heading`, `_ar_has_standalone_heading`, and `apply_ar_row_gates` restrict Stage N `deck_basis` off `annual_report` docs only (results and decks keep it; the orchestrator narrowed the branch's non-deck skip at merge) (`ARCEEIN` p18 `ckpt6#33`, `ALKALI` p98 `ckpt6#57`). Scoped recheck (`ar_r8_scoped.db`) against `base_ar.db` via `regress observations --baseline`: `still_right: 105  broken_before: 94  still_wrong: 17  changed: 17  gone: 7`, `GATE: pass - nothing that was right is wrong now` (`0.336%` status movement vs `ar_r4_scoped.db`). Tests in `reality_engine/tests/test_ar_row_guards.py`.
- **Statement gates after the fy27_v3 r2 re-grade (T-242, 25 Nov 2026, Wolf).** r2 failed on changes (6 wrong of 40). `no_referent` no longer fires when the row's `question_context` is non-empty (all 39 r2 no_referent demotions had the matching question there). `question_passage` now treats a final sentence that is a declarative of 8+ words followed by a ', right?/okay?/no?' tail as a statement (`_TAG_TAIL_RE`), unless it starts like a question (`_INTERROGATIVE_START_RE`: 'So is the margin going to be 20%, right?' still flags); a two-sentence passage whose last sentence is a courtesy tag after a declarative is a statement; the confirmation check ('... is that correct?') still flags first. On r2: question_end 145 -> 85 (60 spared, all managers' explanations in a 14-row read). Test `test_r2_regrade_tag_tails_and_question_context`.

- **Transcript non-content turns dropped and the prepared-remark period anchored (`v2/obs_speaker.py`, T-242, 26 Nov
  2026, updated r3).** The 394 v3 ckpt_0014 grade failed 41R/15P/0W/4J on 4 non-content turns (a deferral, thanks + "open
  the floor", the demo break, a forward-pointer filler) and 4 prepared remarks whose "this quarter"/"the year"/"half
  year"/"previous year" had an empty `question_context`; the r1 reparsed grade (`tx394_grade_r1`) failed 30R/26P/1W/3J
  on wrong relative anchors (`VINCOFE` H1 FY26 -> H2 FY26, `BANKINDIA` May Q4 FY25 -> FY24, `MACPOWER` comparative
  `last year`), figure-bearing prepared remarks left with empty `period`, and 3 J rows (quantification refusals and a
  figure-free `version 2.0` closing wrap-up). Script-only, no prompt or fingerprint change:
  `greeting_only` now also drops a passage made only of (a) call logistics -- `_FLOOR_LOGISTICS_RE` opens the
  floor / takes questions for a sentence of at most 24 words with no measure word (so "we keep our cost and capex
  guidance intact ... open the floor" stays), `_DEMO_LOGISTICS_RE` takes a few seconds break, walks down to the
  products, shows the products or did an informal survey, and `_CONCLUDE_SENTENCE_RE` closes/concludes remarks;
  (b) a deferral- or refusal-to-quantify-only passage (`_DEFERRAL_MARKER_RE` searches anywhere in a figure-free
  sentence; `_REFUSAL_QUANTIFY_RE` drops figure-free refusals with no substantive clause such as "don't want to give
  any futuristic number", "do not calculate ... that way", "not in a position to share", "don't give guidance on that");
  (c) a short forward-pointer filler ("You will see that it does not end here"); and (d) a figure-free generic
  corporate wrap-up summary (`_wrapup_summary_passage` with `_WRAPUP_CUE_RE`, ignoring `version N.M` and fiscal labels
  in `_has_figure`). `obs_speaker.printed_call_period` extracts the call's printed quarter from the transcript header/first
  pages, `observations.call_quarter(known_at, pages=...)` prefers it over `known_at` at all three
  `attach_statement_speakers` call sites (`reparse_db`, `process_window`, `process_page`), and
  `attach_statement_speakers` resolves it too. **r3 (26 Nov, DeepSeek): empty beats wrong - only an explicit
  own-period cue anchors.** `anchored_period` anchors `this/the/current quarter` and `during the quarter` to the call
  quarter, `this/the/current year` and `during the year` to the call's fiscal year, and a named `Qn FYnn` / `for FYnn`
  only when it is the call's own quarter/year and no comparative cue (`Y-o-Y`, `Q-o-Q`, `versus`, `compared to/with`,
  `last/previous year`, `corresponding quarter/period`, `last/previous quarter`) sits before it; a bare `half year`,
  `last/previous quarter` or `full year` stays empty. The r2 default - a kept prepared remark carrying a figure and no
  relative word took the call's reporting period - is removed, because it stored a comparative (`KTKBANK` #36
  781 crore Y-o-Y, `EMSLIMITED` #43 last quarter) or a full-year figure (`CAPACITE` #47 FY25 EBITDA) under the call
  quarter. `strip_leading_speaker_label` drops a speaker label the model copied into the passage's own start
  (`Shri <Name>, MD & CEO` followed by a line break, `<Name> - CFO:`), leaving a verbatim substring; it runs
  before the window, after a snap (which can pull the label line into the passage) and after speaker attribution.
  On the fresh 394 r3 reparse (`tasks/t242_statement_r3_measure.md`) the three W rows now read empty / empty / `FY25`; no R row
  changes beyond `period` (5 R rows whose period had come from the removed default now store empty: `HFCL` #2,
  `ASTERDM` #17, `POONAWALLA` #18, `AEROFLEX` #22, `SAMBHV` #48; `TRIVENI` #11, `UNIMECH` #30 and `HITECH` #59 keep
  theirs). Across the copy `period_source='call_period'` falls 27,022 -> 9,531 and 18,868 statement periods change
  (17,742 emptied, 285 newly set by an explicit cue, 841 relabelled); 363 statements lose a copied label start.
  Tests `test_obs_speaker.py` (`test_tx394_ckpt_0014_non_content_turns_are_dropped`,
  `test_a_product_demo_statement_with_substance_stays`, `test_prepared_remark_period_is_anchored_to_the_call`,
  `test_r3_period_anchoring_explicit_cues_only_and_comparatives_never_anchor`,
  `test_r2_refusals_and_closing_wrapups_are_dropped_while_figure_keeps_them`,
  `test_statement_window_widens_a_connector_fragment_to_the_figure_before_it`,
  `test_statement_window_widens_when_that_to_the_full_year_capacity_sentence`,
  `test_a_copied_speaker_label_is_stripped_from_the_statement_start`); the per-row sample is in
  `tasks/t242_statement_gate_measure.md`. **r4 (26 Nov, Hydrogen):** `anchored_period` wins back the own-period
  cues r3 dropped (`as on / as at / as of / basis <date>` matching the call's period end in any printed date form;
  `quarterly <metric/figure>` and `this quarter's`; `<figure> stood at / was / reached ... (growth|up|increase)
  over <date 1 year or 1 quarter before period end>`) while blocking forward cues (`will`, `expect`, `target`,
  `guidance`, `by FY..`, `next quarter`), `"same quarter last year"`, `"last quarter"`, explicit other `FY`/`H`/`Q`
  (and `_NAMED_FY_RE` when `q != 4`), and future dates; `_is_heading_label` now splits hyphens and recognises
  `ratio`/`yield`/`equity`/`assets`/`deposits`/`advances` so `strip_leading_speaker_label` only strips roster
  speakers or role-word labels (`CEO`/`CFO`/`MD`/`Chairman`/`Director`/`Head`/`Officer`/`Moderator`), never a
  metric heading like `Cost-to-income ratio:`. Tests `test_r4_regains_own_period_cues_across_the_five_evidence_cases`,
  `test_r4_stay_empty_cases_and_w47_remain_unchanged`,
  `test_r4_metric_heading_label_not_stripped_while_roster_and_role_strip`.
  **r5 (26 Nov, DeepSeek): the own-period token bound to its figure wins over the sentence-wide blocks.**
  `anchored_period` asks `_explicit_own_period` first: the call's own `Qn FYnn` bound to a figure
  (`ASKAUTOLTD` "EBITDA in Q1 FY25 at Rs. 103 crore against Rs. 65 crore in the same quarter last year"), and
  `in/during the quarter`, `this quarter` or a non-comparative `for the quarter` bound to a figure anchor the
  call quarter; a named token under a sentence-wide comparative frame (`On a Y-o-Y basis, NII for Q4 FY'26 ...`)
  or directly after `against/vs/compared to/over/from` names the base and never anchors; a forward/guidance
  sentence anchors the named target period in the cue's clause (`for FY25 we expect`, `by FY28`) or the call's
  own `FYnn` on a Q4 call, but not the call's own year on a Q1-Q3 call (`CUB`) and never a relative future cue
  with no named period (`HFCL`). The r4 cues still run after, so no r4 regain is lost. On the fresh 394 reparse
  (`tasks/t242_statement_r3_measure.md` r5 section): period_anchored **9,959** vs r3 9,579 and r4 8,575; +1,651
  statements regain an r3-empty period and 1,276 lose one (mostly r3's forward/relative call-period
  labels, which r4's rule keeps empty); 0 graded-R rows change beyond period, and the non-period counts equal
  r4 exactly (1,153 carried, 589 resolved, 332 short remarks, 295 content-free). Tests
  `test_r5_own_period_cue_beats_sentence_wide_blocks`,
  `test_r5_stay_empty_cases_remain_empty` (renamed in r6), and `test_r4_stay_empty_cases_and_w47_remain_unchanged`
  (`BPLPHARMA` "by FY28" now anchors FY28; `CUB`, `KTKBANK`, `EMSLIMITED` stay empty; r6 moves `IOLCP` to the bound
  "for the quarter" set).
  **r6 (26 Nov, DeepSeek): four narrow period fixes from Eagle's r5 review.** (1) `_FOR_QUARTER_CUE_RE` no longer
  reads the sentence-wide `same quarter last year` as a block: a "for the quarter" bound to the reported figure
  anchors the call quarter while the comparative names the base (`IOLCP` "EBITDA for the quarter rose by 19.5% ...
  up from Rs. 58.2 crores in the same quarter last year", `BLS` 891 crore). `_OWN_QUARTER_CUE_RE` gains
  `(?!\s*(?:\d|of\b|FY\b))`, so "in Quarter 3" / "in Quarter 4" is another named quarter, not "in the quarter"
  (the r5 misread that took `PDSL` to Q2 FY26). `_bound_quarter_before` keeps a bound cue that precedes a forward
  aside: `SOLARINDS` "volume for the quarter grew by 16% ... in line with our annual guidance for the year '25"
  anchors the call quarter, while a cue only *after* the forward word still stays empty (`HFCL`). (2)
  `_NAMED_QUARTER_FY_RE` reads `Q1 of FY27` and `first quarter of FY27` (quarter group 1 or 2, FY group 3; the two
  call sites build the label through `_ORDINAL_QUARTER`), so `ARMANFIN` "Q1 of FY27 has been an encouraging start"
  anchors Q1 FY27. (3) the FY token patterns accept a space, apostrophe or hyphen (`FY '25`, `FY 27`, `FY'27`,
  `FY-27`) and the left single quote, and `_GUIDANCE_NOUN_RE` lets a guidance sentence name its own FY on a Q1-Q3
  call (`AZAD` "guidance of 25%-30% for FY '25" -> FY25) while a guidance-less figure (`CUB` "NIM for FY26") stays
  empty. (4) `_DURING_YEAR_CUE_RE` / `_FIRST_HALF_CUE_RE` resolve "during the year" to the call's FY and "first
  half of the year" to `H1 FY<call fy>` (empty on a Q1 call) at the end of `_explicit_own_period` and, before a
  forward cue, through `_bound_quarter_before`: `TARACHAND` "deployed INR1,434 million during the year" -> FY26
  (not Q4 FY26), `PDSL` "During the first half of the year" -> H1 FY26 (not Q2 FY26), `MMP` "During the year" ->
  FY26 (its printed call period is Q4 FY26; r5's Q2 FY27 was the forward approval target). Tests
  `test_r6_quarter_bound_figure_beats_same_quarter_last_year`,
  `test_r6_q1_of_fy27_form`, `test_r6_named_fy_space_apostrophe_hyphen`,
  `test_r6_year_and_first_half_never_anchor_the_call_quarter` (74 passed). On the same 25,159-page 394
  reparse (`tasks/t242_statement_r3_measure.md` r6 section; five store shards because the live DB had moved to
  38,369 `page_reply` rows / 406,717 observation rows), period_anchored **10,241** vs r5 9,959 and r3 9,575
  (+282 / +666); 1,769 statements regain an r3-empty period, 1,115 lose one and 301 are relabelled (r5
  1,651 / 1,276 / 230); `tx394_grade_r2` 0 of the 36 graded-R rows change at all (0 beyond period), and the
  11 non-period statement changes are the same speaker/status rows r5's review records from r4. The non-period
  counts equal r5 (1,153 carried, 589 resolved, 332 short remarks, 295 content-free, 3,687 speaker unverified);
  `test_observations.py` 177 passed.
  **r7 (27 Nov, DeepSeek): the explicit own-period cue bound to its figure anchors.** Wolf review: a past-tense recap that names "Qn FYnn" keeps that named FY (a bare "Q4" takes the call's FY). (1) a named FY bound by
  "for/in/during ... FYnn" anchors that FY (`YASHO` "planned outlay for FY27" -> FY27); inside the call's own year
  only a plan/guidance/target/outlay word (or a "for the full year FYnn" reporting phrase) does, so `CUB`
  "NIM for FY26" stays empty; a bound FY after a comparative connector (`over`, `versus`, `compared to`, W #47
  "in FY '24") names the base and never anchors. (2) a quarter cue ("in this quarter", "for the quarter",
  "this time", never "this time last year") is searched over the whole sentence, so it anchors the figure before it even when a forward word
  opens the sentence (`TRIVENI` "... you will note ... broadly been the same in this quarter"; `PSB` "this time
  these slippages are at Rs.207 crores ... for the quarter ... will be annualised"); a cue whose clause holds no
  figure (HFCL) still stays empty. (3) a guidance "for the year" bound to a figure is the guidance year -- the
  coming FY on a Q4 call, the current FY on a Q1-Q3 call (`HINDZINC` Q2 FY26 -> FY26); "for the year ended
  <date>" is not a target. (4) "stood/stands/reached <figure>" with only a year-on-year comparative and no named
  period is the call period (`WELENT` "Revenue from operations stood at INR845 crores, marking a 9% year-on-year
  decline" -> Q1 FY26, the transcript's printed header period); a "was ... Y-o-Y" row or
  a named period is left alone. (5) a past-tense recap ("last earnings call ... had shared ... close Q4") keeps
  its own quarter in the call's FY (`TARACHAND` Q4 FY26, not the later FY27 sentence) and a started operation
  ("has started/commenced/commissioned ... 1.8 to 3 million units") keeps the call period (`UNOMINDA` Q2 FY25);
  a "this year"/"during the year" cue, a bare 19xx/20xx year, or a named period in that sentence keeps its own
  meaning. Tests `test_r7_yasho_planned_outlay_for_fy27_anchors`,
  `test_r7_psb_this_time_and_for_the_quarter_beat_the_trailing_forward`,
  `test_r7_triveni_this_quarter_after_you_will_note_anchors`,
  `test_r7_hindzinc_guidance_for_the_year_takes_the_guidance_year`,
  `test_r7_welent_stood_at_with_only_a_yoy_comparative_is_the_call_period`,
  `test_r7_tarachand_recap_keeps_its_quarter_and_never_moves_to_fy27`,
  `test_r7_unominda_completed_action_keeps_the_call_period`,
  `test_r7_keep_cases_hold_the_r3_to_r6_periods` (82 passed). On the same 25,159-page 394 reparse
  (`tasks/t242_statement_r3_measure.md` r7 section; six store shards): 11,296 statement rows carry an anchored
  period (r6 shards 10,190; r3 copy 9,528); 2,742 statements regain an r3-empty period (r6 1,769), 984 lose one
  (r6 1,115) and 363 are relabelled (r6 301; seed-7 15 relabels graded 7 better / 6 neutral / 2 worse, r6
  2-3 worse). `tx394_grade_r2`: 0 of the 54 matched pack rows change (the 36 graded-R rows included; the one
  pack row the wider rule had anchored, ASTERDM p4, is empty again). `test_obs_speaker.py` 82 passed,
  `test_observations.py` 177 passed.
  **r8 (27 Nov, DeepSeek):** the bound-FY cue reads a two-year span ("FY25-'26", "FY 25-26") as
  the year ending in the second pair (FY26, where it read FY25 before), and the leading "FY '25" keeps FY25.
  **r8b (27 Nov, DeepSeek; Eagle's r8 review):** a base cue ("a year ago", "last year", "previous year",
  "same period last year") blocks the call/guidance year only when it binds "for the year" itself ("for the
  year a year ago", "last year, for the year"); an own figure compared against or over the base keeps its year
  ("Revenue for the year was INR 1,200 crores against INR 1,000 crores last year" on a Q4 FY26 call is FY26,
  "... last year; for the year we expect 18%" is FY27), while "Revenue for the year a year ago was 900 crores."
  stays empty. A two-year span needs consecutive years in the plain FY token too ("FY27 - 20% growth" / "- 25
  crore" is FY27, never FY20/FY25; "FY27/28" is FY28), and a leading "For FY27," binds the FY to the figure
  after the comma ("For FY27, 20% to 25% revenue growth." is FY27), while CUB's "NIM for FY26" on a Q1 call
  stays empty.
  Tests `test_r8_base_year_cue_never_takes_the_guidance_or_call_year`,
  `test_r8_bound_fy_two_year_span_takes_the_ending_year`,
  `test_r8_review_span_needs_consecutive_years_not_a_figure`,
  `test_r8b_base_cue_blocks_only_when_it_binds_for_the_year`,
  `test_r8b_explicit_fy_span_needs_consecutive_years`,
  `test_r8b_leading_for_fy_comma_binds_its_figure` (`test_obs_speaker.py` 89 passed,
  `test_observations.py` 177 passed); no reparse measure this round (operations stop 08:00).
  **r9 (27 Nov, DeepSeek; Eagle's r9 review of r8b), `reality_engine/v2/obs_speaker.py`:** a reported "for the
  year" -- a reporting verb (was, were, stood, grew, rose, declined, is at) and its figure before any forward
  word (`_REPORTING_YEAR_VERB_RE`, `_reported_year_before_forward`) -- is the call's own FY on a Q4 call
  ("Revenue for the year was INR 1,200 crores and we expect 15% growth next year" -> FY26) and never the call's
  FY on a Q1-Q3 call (it is a year-to-date figure there), while a forward word before the phrase in its clause
  ("We expect revenue for the year to be around INR 1,500 crores") is the guidance year (FY27); tests
  `test_r9_reported_for_the_year_before_a_forward_word_is_the_q4_call_year`,
  `test_r9_forward_word_before_for_the_year_takes_the_guidance_year` (`test_obs_speaker.py` 92 passed,
  `test_observations.py` 177 passed); no reparse measure this round (operations stop 08:00).
  **r9b (27 Nov, agy Gemini 4 Hydrogen, Wolf):** `_search_forward_cue` / `_is_past_forward_cue` and
  `_has_present_guidance_noun` exclude past-tense forward verbs and `"had"` + participle ("We expected revenue
  for the year to be INR 1,100 crores, and it came in at INR 1,200 crores." -> FY26, "We had targeted EBITDA
  for the year of INR 300 crores and delivered INR 320 crores." -> FY26, `"was expected"` -> FY26) while keeping
  present/future cues ("We expect revenue for the year to be INR 1,100 crores." -> FY27, `"is expected"` ->
  FY27); test `test_r9b_past_tense_forward_verb_recap_never_takes_guidance_year` (`test_obs_speaker.py` 93
  passed, `test_observations.py` 177 passed).
  **r9c (4 Dec, Wolf; fixes the independent review of r9/r9b, empty beats wrong):** (1) `_is_past_forward_cue`:
  a bare "expected/targeted/projected" is now FORWARD; it is a recap only after a subject pronoun
  (`_SUBJECT_PRONOUN_BEFORE_RE`: "we expected", "we originally targeted") or a past auxiliary ("had targeted",
  "was expected"); "as/than (we) expected" is a recap only when the sentence holds a past reporting verb
  (`_PAST_CLAUSE_VERB_RE`, now with "turned"); "through/via targeted launches" is an adjective
  (`_ADJ_PREP_BEFORE_RE`). "Capex targeted for the year is INR 500 crores." (Q4 FY26) -> FY27; BALRAMCHIN
  "targeted for commissioning in Q3 FY27" keeps Q3 FY27. (2) `_GUIDANCE_YEAR_CUE_RE` skips "for the year and
  (the) quarter ended" (PIDILITIND Q4 FY22 -> empty, was FY23). (3) `_guidance_word_before`: a forward word
  inside reported speech (`_in_reported_speech`: said/mentioned/guided/told/promised/indicated/stated/committed
  ... will) or a prenominal participle ("a projected consumption") never makes "for the year" the guidance year
  ("We said we will grow 20% for the year and we delivered 22%." -> empty). (4) `_reported_year_has_base`: a
  leading "Last year," or a last/previous/prior year before the next clause break after a reported "for the year
  was <figure>" gives empty, never the call's FY. (5) `_recap_year_on_q1_q3`: a recap verb bound to "for the
  year" with a figure on a Q1-Q3 call is the call's FY (INDHOTEL Q3 FY26 "for the full year, we expected to be in
  high 40s" -> FY26, restored). Tests `test_r9c_*` (5) and the r9b test now pin exact values
  (`test_obs_speaker.py` 98 passed, `test_observations.py` 177 passed). Real-data check (in memory, read-only,
  4,548 statements of p20new/u8/q12/n10 with "for the year"/guid/expect/target): 16 disagreements with main, 15
  right, 0 wrong, 1 unclear; the review's 3 blanked rows are restored and its wrong years are gone
  (`tasks/t242_statement_r3_measure.md`).

### P. Checkpoint grading packs: one command, two rubrics (T-242, 25 Nov 2026)

`python -m reality_engine.scripts.grade_pack` is the repo version of the ad-hoc `C:/RealityEngine/t242/packs/mkpack.py`. It takes every verified row of `--record-type number|statement|guidance` named by the checkpoint, fills to `--size` (default 60) from the observation DB's verified rows of that type with `--seed` (a new symbol first, at most two rows per document), and writes each row with `page_text`, `previous_page_text` and `in_checkpoint`; `<out>_part00.jsonl`, `<out>_part01.jsonl` hold the `--split`-row halves (default 30) for two graders. Store DBs come from `--stores-glob` (skipping `*pages.db` and `*_ocr.db`) and are mapped through `doc_page.doc_key`; every DB is opened read-only. It prints the row count, how many came from the checkpoint and how many pages are missing.

```bash
python -m reality_engine.scripts.grade_pack --db <observation db> --ckpt <ckpt.jsonl> \
    --stores-glob "C:/RealityEngine/tg_build/full394/*/*.db" --record-type statement \
    --seed 7 --out C:/RealityEngine/t242/packs/v3_ckpt6.jsonl
```

Graders score the halves with `docs/grading/statement_rubric.md` (R/P/W/J plus the `qc` column that checks `question_context` against the printed analyst question) and `docs/grading/number_rubric.md` (R/P/W/J for deck/AR numbers: the printed value, the company's own, measure/period/unit/scale/basis right; J for page/note/clause numbers, years and label-duration echoes). Tests: `python -m pytest -q reality_engine/tests/test_grade_pack.py` -> 4 passed.

## Skills catalog and rule hooks (T-243, Owner 25 Nov 2026)

Repeatable workflows live as project skills in `.claude/skills/<name>/SKILL.md` (tracked in git, seen by Wolf and Eagle; call by name or let the description trigger them). Each is a short, exact recipe: inputs, commands, accept bar, pitfalls from past failures. Update a skill in the same change as the workflow it describes.

| Skill | Use |
|---|---|
| `free-model-bakeoff` | choose a free model for a reading/OCR job; gate each on one call; never call paid ids |
| `checkpoint-grade` | 60-row non-author grade of a reader checkpoint; `read_gate` record; fix.md on fail |
- **Reading never blocks; grades decide verified (Owner, 26 Nov 2026, Wolf).** `reality_engine/v2/read_gate.py` `check` no longer raises on a missing/failed checkpoint or a missing pass; it prints the pending reviews (old behaviour only with `REALITY_READ_GATE_STRICT=1`). `reality_engine/v2/observations.py` writes each 2,000-page checkpoint and keeps reading. `read_gate.latest_grade_share(out)` = W+J share of the latest `ckpt_*.grade.json` (counts R/P/W/J); `verified_allowed(out)` is false above `CORRUPT_SHARE = 0.10`. `reality_engine/scripts/load_observations.py` now loads `obs_ar_fy27.db` (before the older `obs_ar_91_m.db`) and `obs_results_fy27.db` (source `results`), and `_cap_unverified` loads an output's `verified` rows as `unverified` (`status_reason` += `graded_sample_over_10pct`) while its latest graded sample is over 10% (26 Nov: results 11.7%, AR 20% capped; decks 3.3%, transcripts 3.3-6.7% keep verified). Tests `test_default_never_blocks_reading_on_missing_or_failed_grades`, `test_default_verified_allowed_only_at_or_under_ten_percent`.
- **Filed-XBRL cross-check (T-242, 26 Nov 2026, Wolf).** `reality_engine/v2/xbrl_crosscheck.py` compares each results number row (own company scope, no segment, a quarter period) with the store's `fin_quarter_xbrl` at the same line (`MEASURE_TO_XBRL`), quarter end and basis; tolerance 1% or half the last printed digit. Verdicts `xbrl_match` / `xbrl_unit_fix` (exact power of ten; `fix_scale`) / `xbrl_contradicts` go to `D:/RealityEngine/checks/xbrl/<db>.jsonl`; an empty basis is never called wrong; exceptional items and inventory changes match on sign convention. `load_observations` adds every hy4 output's XBRL verdict file to `CHECKS` and `_apply_check_status` serves a match `verified` (even in a capped doc type), a contradiction or unit fix `unverified`. First run on obs_results_fy27 (r3c): 863 match (499 unverified -> verified), 28 unit fixes, 65 contradictions (33 were verified). Architecture: `docs/CONTINUOUS_STORE_ARCHITECTURE.md`. Tests `reality_engine/tests/test_xbrl_crosscheck.py`. `reality_engine/scripts/load_observations.py` `_ro` and `_cols` wait up to 300 s for a hy4 writer's lock, and `reality_engine/v2/observations.py` `create_db` puts every hy4 output DB in WAL journal mode so readers are never locked out by a loop's write, since loops now write while loads run. Match rule tightened (Eagle 26 Nov): `xbrl_match` needs the stored figure to equal the filed one at the printed precision (`_printed_agrees`: half a unit of the last printed digit, or a press-release cut-short like 330 for 330.53); within 1% but off the printed digit is `xbrl_near` (served unverified, filed value in `check_fields`), so a misread digit (AHLEAST (578.22) vs 576.22) is never verified. Annual-source contradictions are not installed (70% precision).

- **Filed-XBRL cross-check (T-242, 26 Nov 2026, Wolf; annual/half-year extension, dsh DeepSeek).** `reality_engine/v2/xbrl_crosscheck.py` compares every hy4 number row (own company scope, no segment) with two filed sources. `fin_quarter_xbrl`: a quarter P&L period at the same line (`MEASURE_TO_XBRL`), quarter end and basis (the original check; first obs_results_fy27 run: 863 match, 28 unit fixes, 65 contradictions). `fin_annual_line` (`statement` BS/P&L/CF, `period_type` H1/FY/Q): a BS row on its as-at date (`as_at_date`; a fiscal-year label maps to 31 March), a P&L/CF row only when the printed duration and end date both agree (`duration_end`: half year -> H1, year -> FY, quarter -> Q; a two-date span must sit in the duration's day range), and cash-flow sign-convention lines (capex, purchase of PPE/intangible, dividends, repayment, taxes, leases) on |value|; `cash_and_cash_equivalents` may confirm against `cash_and_equivalents` or the cash-flow closing balance `cash_flow_statement_cash`. One verdict per row: a match in either source wins, a contradiction only when no source matches. Tolerance 1% or half the last printed digit; an empty basis is never called wrong; a mismatch against a store-derived (`is_reported=0`) line never contradicts. Verdicts `xbrl_match` / `xbrl_unit_fix` (exact power of ten; `fix_scale`) / `xbrl_contradicts` go to `D:/RealityEngine/checks/xbrl/<db>.jsonl`; `load_observations` adds every hy4 output's XBRL verdict file to `CHECKS` and `_apply_check_status` serves a match `verified` (even in a capped doc type), a contradiction or unit fix `unverified`. Run 26 Nov 17:56 IST on obs_results_fy27: 2,812 verdicts = 2,448 match rows (1,977 P&L / 328 BS / 143 CF; 13 of them sign-convention), 132 unit fixes, 232 contradictions (8.3% of compared rows; 66 verified rows would be demoted); obs_ar_fy27: 0 verdicts -- none of its 588 small-cap symbols carries a 31 March FY/BS line (247 are in the annual table only on H1 30 Sep lines). Seed-7 judgment of 20 annual-source contradictions: 14 real read errors, 6 store-side matcher misses (other_expenses aggregation, total_equity vs owners' equity, a stale share-capital line) -> 70%, below the 80% bar, so the annual contradiction file stays in `.tmp/checks_xbrl` until those store lines are normalised; the match side is safe. Evidence `tasks/t242_xbrl_annual_measure.md`. Architecture: `docs/CONTINUOUS_STORE_ARCHITECTURE.md`. Tests `reality_engine/tests/test_xbrl_crosscheck.py` (10 passed). `reality_engine/scripts/load_observations.py` `_ro` and `_cols` wait up to 300 s for a hy4 writer's lock, since loops now write while loads run.- **Read provenance on every row (Owner, 26 Nov 2026, Wolf).** `reality_engine/v2/observations.py` writes `read_model` (e.g. `opencode-go/hy4-flash-free`), `read_gateway` (`gateway_of`: opencode-go / opencode-zen / kilo-gateway / google-ai-studio / deepseek-api / ...), `read_harness` (`READ_HARNESS_DEFAULT` = `reality_engine.v2.observations (direct HTTP)`, override `REALITY_READ_HARNESS` when agy, Claude Code, dsh or the OpenCode harness reads) and `prompt_fp` (doc type:prompt fingerprint) beside `reader` and `read_at` on every observation row (`MIGRATIONS` adds them to old DBs). `reality_engine/scripts/backfill_read_provenance.py` fills rows read before this from `reader` and `page_reply.fingerprint`. `reality_engine/scripts/load_observations.py` carries them into `obs_fact` (`_select_list`: a source DB without a column gives NULL). Purpose: when a better or cheaper model arrives, the rows a given model/gateway/harness/prompt read can be found, compared and replaced; raw documents stay on Drive for re-reading. Test `test_read_provenance_on_rows_and_backfill`. `reality_engine/research/filing_events.py` writes the same four columns on every `event` row (T-242, 26 Nov, dsh): a model row carries `opencode-go/hy4-flash-free`, `opencode-go`, harness `reality_engine.research.filing_events (direct HTTP)` (`REALITY_READ_HARNESS` overrides) and the event `prompt_fp` (`prompt_fingerprint()`); a script/computed row carries `read_model='script'`, empty gateway and prompt, and harness `reality_engine.research.filing_events`; `_ensure_event_columns` adds them to an old events DB and the `load_observations` column union carries them into store `filing_event`. Tests `test_model_row_carries_read_provenance_and_env_harness`, `test_script_row_carries_script_provenance`, `test_old_event_db_is_migrated_with_the_four_columns`.
- **Two copies of every capped file (Owner, 26 Nov 2026, Wolf).** `reality_engine/scripts/doc_ledger.py`: the pre-commit hook on main runs `doc_ledger.py staged`, which appends every line added to or removed from a capped start file (`tasks/RULINGS.md`, `tasks/STATE.md`, `AGENTS.md`, `tasks/TASKS.md`) to `docs/ledgers/<NAME>_LEDGER.md` (date, branch, author; never trimmed) and regenerates `docs/rulings/RULINGS_FULL.md` (rules in force + every earlier wording); `backfill` rebuilds all ledgers from git (26 Nov: 89 / 731 / 21 / 192 changes). `reality_engine/scripts/ruling.py add --quote "..."` appends Owner's own words to `docs/rulings/RULINGS_VERBATIM.md`. Skills added: `store-accuracy-review`, `model-ladder`, `read-provenance`, `record-ruling`. Tests `reality_engine/tests/test_doc_ledger.py`, `test_ruling.py`.
- **Lean MSI to Drive (T-245, Owner 26 Nov 2026, Wolf).** By Fri 27 Nov 10:00 IST the MSI keeps only code, env, live stores and live hy4 DBs; data-heavy folders go to `gdrive:InfoDiffusion_archive`. Raw documents: `reality_engine/scripts/raw_to_drive.py` (md5 against the whole archive, msi_raw layout raw_store reads, never deletes a DB). Everything else: `reality_engine/scripts/lean_to_drive.py` (plan by default; `--go` = `rclone copy --checksum` to `lean_2026-11-26/<dest>`, `rclone check --one-way --checksum`, then a Python delete; skips the keep list `C:/RealityEngine/t242/T-245_keep_local.txt` + `KEEP` (registered stores, loader sources, live hy4 outputs, checks) and anything written in the last 24 h; log `C:/RealityEngine/t242/T-245_lean.log`). Inventory `C:/RealityEngine/t242/disk_inventory_2026-11-26.txt`. Personal folders on D: are never touched.
- **Arithmetic verdicts at load (26 Nov, Wolf after Eagle's review).** `reality_engine/scripts/load_observations.py` reads `D:/RealityEngine/checks/arith/<db>.jsonl` (from `reality_engine/v2/arith_checks.py`) before the XBRL file; an `arith_*` flag serves the row `unverified` except `arith_sum_mismatch` on an `is_total` row (Eagle: in 2 of 3 sampled groups the printed total was right and the stored children partial); an `xbrl_match` outranks any arithmetic flag. Test `test_loader_arith_flags_never_downgrade_a_total_and_xbrl_match_wins`.
- **Arithmetic check layer (T-242, 26 Nov 2026, dsh DeepSeek).** `reality_engine/v2/arith_checks.py` flags stored number rows whose arithmetic cannot hold, script-only, one verdict per flagged row to `D:/RealityEngine/checks/arith/<db>.jsonl` (keyed by the source `observation_id`; `--out-dir` overrides the directory, written to `.tmp` then replaced). `arith_sum_mismatch`: a primary-statement `is_total=1` group (Expenses, Income, tax, OCI, Assets, Equity and liabilities; keyed by doc/page/series/period/basis) whose printed children do not sum to it beyond 1% or printed rounding; the total and each child are flagged, and `arith_unit_suspect` flags only one child when it alone explains the gap by a power of ten (`fix_scale`, `fixed_value`). `arith_subset_as_total`: a component of a larger same-measure total on the same page, period and basis stored under a canonical total measure (`raw_material_cost`, `capital_work_in_progress`, `borrowings`, `revenue_from_operations`, `total_*`). `arith_sign`: a loss label stored positive, or a printed `(x)`/`-x` stored positive. `arith_jump`: the same symbol/measure/basis jumps 90-110x against an adjacent period and disagrees with the rest of the series. Cash-flow statements, notes/disclosures, segment and exposure tables, duplicate labels, mixed-level trees and two-column reads are skipped rather than guessed. Run 26 Nov on `obs_results_fy27` (589 sum, 5 unit, 4 subset, 79 sign, 1 jump), `obs_ar_fy27` (64 sum, 543 subset, 46 sign) and `obs_decks_fy27` (145 sum, 5 unit, 2 subset, 8 sign, 4 jump), 1,495 verdicts; 20-row seed-7 samples: sum 19/20 (group-level), unit 9/9, subset 20/20, sign 19/20 (the one miss is a percent unit, now excluded), jump 4/5. Known miss: a wrong column inside a cash-flow table (ADVENZYMES p7) is not flagged because cash-flow sections are skipped by design. Tests `reality_engine/tests/test_arith_checks.py`. The loader is not wired: Wolf applies the verdict files in `load_observations` after review.
| `hy4-store-load` | recheck on a copy, verify, swap with backup, `load_symbols`, frozen copies for frozen banks |
| `retrieval-audit` | 48 fresh questions, in-process lookups, R/P/W/M/N, comparison with earlier audits |
| `worker-brief-merge` | prescriptive brief template, review, merge recipe, review row, `By:` line |
| `row-contract` | fields every number / statement / guidance row must carry and the checks behind them |

Standing rules are enforced in two layers:
- `reality_engine/scripts/rule_guard.py`, a **PreToolUse** hook in `.claude/settings.json` (Bash, PowerShell, Read, Grep, Glob, Edit, Write): blocks (exit 2) the private Manual Dumps folder, `Downloads\Telegram Desktop`, reading credential files or printing `*KEY*/*TOKEN*` variables, `git push` of anything but an explicit `main` (dry runs pass), and paid model ids (DeepInfra, Zen MiMo/hy4, paid Kilo/OpenRouter routes), and killing processes by name (taskkill /IM, Stop-Process -Name, pkill/killall of python, node, bash or claude): on 25 Nov 21:14 a helper's kill-by-name of python took down 3 workers, the MCP servers and every uploader of both accounts; kill by PID only. Text written through a `cat`/`tee` heredoc is not scanned (it is data); interpreter heredocs are. A guard error never blocks. `--explain` lists the rules. Replayed on 9,855 past calls: 1 block, a real Telegram Desktop access; 0 false blocks. Tests: `reality_engine/tests/test_rule_guard.py`.
- `ops_gate.py` (Stop hook) keeps the state rules that a single call cannot show: DB on the HDD, two hy4 writers, heartbeat, idle workers, quota pace, worker limit.

## Embedding coverage

`reality_engine/scripts/embedding_coverage.py` reports document coverage by source and model in `embedding_coverage.db`. It counts indexed chunks separately for each model. Extracted call facts do not count as embeddings.

## Daily prices and filings run (T-264, 23 Dec 2026, live)

Reviewed and merged on 23 December; both Windows tasks are on. The War Room supervises the first live evening, 23 December
20:00. The check at 08:00 that morning said "full run missing": right, because no evening run existed yet.
`RealityEngine-DailyIngest` targets 20:00 IST and `RealityEngine-DailyIngestCheck` targets 08:00.
The commands below are safe local checks. A dry run exits 1 before the first successful full run.

```powershell
python -B -m reality_engine.scripts.daily_ingest --dry-run
python -B -m pytest -p no:cacheprovider -q reality_engine/tests/test_daily_ingest.py
```

### Coverage and dates

`reality_engine/scripts/daily_ingest.py` loads its explicit session list from
`reality_engine/data/exchange_calendar.json`: exchange, source URL, retrieval date, the exchange's own
holiday lists, `special_sessions` and the explicit `sessions`. **Covered through 31 December 2027.** 2026 dates
come from NSE's trading-holiday list (read 23 Dec 2026). 2027 dates come from NSE's equity circular of 22 December
2026 (`https://nsearchives.nseindia.in/content/circulars/CMTR78111.pdf`): 10 weekday and 9 weekend holidays, the same
19 dates as the derivatives circular FAOP78112, giving 252 sessions including the Muhurat session of 29 October 2027.
BSE's own 2027 list was not read. A holiday or weekend session declared later (an election, a weekend Budget) must
be added by hand from its circular; `reality_engine/tests/test_daily_ingest.py` pins the count. The last held anchor is 22 December; the first due session is 23 December at 19:30 IST.
The 08:00 check and the patrol row carry `calendar_warning` ("exchange calendar ends YYYY-MM-DD (N days)")
from 15 days before the list ends; the evening after it ends fails with `exchange calendar expired`.
To extend, refresh the file from the exchange's own list and keep the anchor and old dates. No feed in this
set accepts an empty session.

| Feed | What must agree before insertion |
| --- | --- |
| `nse_full` | Full report, UDiFF cash market and MTO declared count, sequence, keys, OHLC, turnover, trade and delivery quantities. Require all EQ, BE, BZ, SM, ST, SZ, GS, GB, IV, RR and E1 keys. BE and BZ publish paired dashes. Other debt series may appear but have no completeness guarantee. |
| `bse_equity` | BSE cash market and gross delivery ZIP must match on every scrip, volume and whole-rupee turnover. Both tables commit together. |
| `nse_index` | Every core index present (`daily_checks.CORE_INDICES`: the broad, size and sector indices the code reads, and India VIX), date in day-first slash or hyphen form, close and fields. Other names held by a session in the previous 15 days but absent are written to the receipt as `missing_names`; the day is fetched again on following evenings (up to 7 days) and only new names are added. A stored row is never deleted or rewritten; a changed value is a filed conflict. |
| `nse_tri` | Official NSE total-return values for `NIFTY 50`, `NIFTY 500`, `NIFTY MIDCAP 150` and `NIFTY SMALLCAP 250` from `niftyindices.com/BackPage/getTotalReturnIndexString` (same source as `fetch_index_tri.fetch_nse`, 25 calendar-day query covering the last 10 sessions each evening; the warm-up and each of the four requests publish their own watchdog deadline above their timeout, so a slow site fails the feed and never gets the worker killed). Preserves `fetched_at` on matching held rows; any differing value in `day` or the 10-session window is a conflict that stops the batch without overwriting. Missing earlier-session values in the window are recorded in `missing_names` (`date:index_name`) and mark the receipt incomplete; if `day` is verified while an earlier window session is short, the evening run re-reads `nse_tri` to backfill it. |
| `bse_benchmarks` | One dated response each for Sensex, BSE IPO and BSE 250 SmallCap. Extend their derived TRI from the preceding session's held TRI, price and dividend yield with the existing 0.8 factor. A missing input or broken chain stops this feed. **Partly covered** (below). |
| `cash` | Both categories and net arithmetic from [NSE combined cash activity](https://www.nseindia.com/reports/fii-dii), plus that day's checked Nifty 50. Only when NSE already reports a later day, request a single older day from Moneycontrol and mark its source. `fetch_fiidii_moneycontrol.py` supplies the decoder with a length check. |
| `participant_volume` | Four client categories and their totals by instrument, side and client. |
| `nse_deals` | NSE bulk and block deal CSV (`historicalOR/bulk-block-short-deals`, daily, NSE session): exact header, every row dated to the session, BUY/SELL, positive quantity and price, unique sequential key per security/client/side. A valid header with no rows is the source's own "none today"; an error page or cut row is rejected. |
| `bse_deals` | BSE bulk and block deal JSON (`BulkDealData_ng`, DealType 1 and 2 for the one session): wrapper `{Table: [...]}` required, every row dated to the session, P/S read as BUY/SELL, positive quantity and price, unique sequential key per scrip/client/side. An empty `Table` is the source's own "none today" (BSE block deals were empty on 22 December). |
| `nse_pit` | NSE PIT filing list (`corporates-pit-gg`, equities and SME, one session): wrapper `{data: [...]}` required, every filing carries a numeric app id, an XBRL link and broadcast/dissemination stamps dated to the session, unique `(app_id, segment)`. Empty `data` is the source's own "none today". Stores the filing list metadata and XBRL/iXBRL links in `mkt_nse_pit_filings` (transaction facts are not parsed). **BSE insider trades are not covered**: BSE's `RTAPITDataDownload_ng` CSV is header-only since 2023. |
| `bse_announcements` | BSE market-wide announcements (`AnnSubCategoryGetData`, 50-row pages written to the separate `bse_announcements.db` table `ann`, live schema). The list grows while it is read, so `ROWCNT` may rise between pages and a row can appear twice (kept once, latest copy); page 1 is read again until it brings no new id, at most five passes. Every row needs `NEWSID`, `SCRIP_CD` and a `DT_TM` dated to the session; a falling count, a number of distinct ids different from the last `ROWCNT`, or one id under two companies rejects the day. `ROWCNT 0` with an empty `Table` is the source's own "none today". Rows carry BSE's `ATTACHMENTNAME` (the attachment link key; no PDF is fetched) and the NSE symbol resolved from the main store's `security_master` then `master_companies` (same mapping as `fetch_bse_announcements_daily.py`). **NSE company announcements are not covered**: there is no market-wide live table for them. |
| `corporate_actions` | NSE corporate actions (`corporates-corporateActions`, equities and SME for the one session): JSON list required, every record normalized by `reality_engine/corporate_actions.normalize`, with an ISIN, symbol and `ex_date` equal to the session, unique `(isin, subject, ex_date, action_type)` across both lists. The 16 live columns are inserted by name (`id` and `fetched_at` stay default); an empty list is the source's own "none today". |
| `results_calendar` | NSE board-meeting calendar (`corporate-board-meetings`, equities and SME), one JSON list per calendar month covering session-10 days to session+90 days (4 window requests per index). Every window must be present, each row must parse with a symbol, `bm_date` inside its own month window and `bm_timestamp`; rows are kept for the session's intimation date and keyed like the live `board_meetings` table (nine columns, `fetched_at` default). Each segment reply is validated on its own (window lists present, rows parse, `bm_date` inside its window); an empty segment is a normal session (zero SME intimations happen weekly), and only the joined equities+SME list being empty for the session fails, so yesterday's lists are refused rather than read as an empty day. **ISIN:** only a valid ISIN (shape and check digit, `board_meeting_isin.valid_isin`) is stored; for SME rows, whose exchange field is a running number (81464), the stored isin is the company ISIN for the NSE symbol on the notice day from the shared `board_meeting_isin.BoardMeetingIsinResolver` (dated `symbol_isin_history` window covering the notice day, or at most 45 days after the symbol's newest window with no other company holding it since; other dated sources contradicting the candidate give the unique same-company predecessor, else NULL). **Filed results** are not part of this run: `daily_results.py` feeds `results_xbrl.db` ("January live path" below). |
| `price_bands` | NSE `sec_list_DDMMYYYY.csv`: exact five-column header, five fields a row, symbol and series required, band one of 2/5/10/20/40 or "No Band"/"No band", unique `(symbol, series)`, never empty (the file always lists the exchange universe, so a header-only answer is refused). The source has no date column, so a file whose hash equals the preceding session's receipt hash is refused as yesterday's file; the stored remarks are kept as printed. |
| `participant_oi` | NSE `fao_participant_oi_DDMMYYYY.csv`: quoted title line dated to the session, exact 15-column header, exactly five labelled rows (Client, DII, FII, Pro, TOTAL), non-negative integers. Each row's six long and six short components must be within one contract of its printed totals (NSE prints occasional one-contract differences across its raw files), TOTAL long must equal TOTAL short and be positive, and each client column sum must be within one contract of TOTAL. Written to live `mkt_nse_participant` as five `kind='oi'` rows (10 rows/day with `participant_volume`). |

`daily_checks.py` marks a written feed **partly covered** whenever it does not return every row the live
table received before 23 December, with the exact missing part:
- `bse_benchmarks`: `mkt_bse_index_daily` has **149 of 152 index codes per session missing** (only
  SENSEX, IPO, SPB25SIP are fed; live days before 23 held 152/day). The 4 official NIFTY `index_tri`
  rows are now fed nightly by `nse_tri` (removed from `PARTLY`, T-266). The missing 4-10 Nov 2026
  BSE sessions (5 trading days: 4, 5, 6, 8, 9 Nov; 10 Nov Diwali holiday) have a fetched, non-applied
  plan with undo keys at `D:/RealityEngine/experiments/index_builder_20261225/bse_gap_20261104_10_plan.json`
  (15 `mkt_bse_index_daily` rows, 15 derived `index_tri` rows; live store untouched for lead apply).

`participant_oi` closes the previous partial `participant_volume` feed: live `mkt_nse_participant` held 10
rows/day (5 `kind='vol'` and 5 `kind='oi'`), and the runner now writes both sets.

Feeds with no checked daily path are listed `not covered`: debt series outside NSE equity coverage, BSE insider
trades, NSE PIT XBRL transaction facts, SAST disclosures, NSE company announcements list, filed results lists,
call links and documents, circuit hits, short sales, NSDL FPI, FII derivatives.
The manual `fetch_bse_announcements_daily.py` rejects missing page totals, duplicate IDs and incomplete pages.
`fetch_index_tri.py` uses the consecutive-session extension for manual BSE derivation and the manual NSE
official TRI rows. Neither command runs nightly. The historical annual downloaders, manifest loaders and
security-table builder remain outside the runner. Never use the builder as a daily step. It rebuilds
identity history and can count overlapping ZIPs twice.

### Readers of the market tables (code search, 23 December 2026)

The daily runner fills `mkt_nse_full_daily`, `mkt_bse_eq_daily`, `mkt_bse_delivery_daily`,
`mkt_nse_index_daily`, `mkt_bse_index_daily` (3 codes), `index_tri` (3 derived BSE and 4 official NSE names),
`mkt_fii_dii_cash` and `mkt_nse_participant` (`kind='vol'` and `kind='oi'`). `daily_price_delivery` last held 2026-10-23 and
`mkt_nse_eq_daily` last held 2021-10-29; neither is written by the runner.

- `reality_engine/query/v4/execute.py` `traded_close` and `panel_delivery` (was a mixture: stale NSE
  `daily_price_delivery` with fresh BSE `mkt_bse_eq_daily`) now read **NSE first from `mkt_nse_full_daily`**
  joined to `symbol_isin_history` on the session's symbol validity window (EQ series preferred, symbol
  spelling as filed), then BSE from `mkt_bse_eq_daily` / `mkt_bse_delivery_daily`; units (`INR`, `shares`, `%`)
  and dims (`exchange=NSE|BSE`) unchanged. For a session after this ISIN's newest
  `symbol_isin_history` run ends, the newest mapping's symbol is reused for the printed NSE
  row only when no later mapping gives that symbol to another ISIN, and the traded-close
  answer names the mapping end date and basis; a BSE close is named BSE (not NSE). Other
  readers of `symbol_isin_history` with a spanning-window join: `scripts/fetch_eq_bhavcopy_gaps.py:96`
  (gap backfill selector, not a price answer; the runner extension below keeps its windows
  current) and `query/planners/resolve.py` (identity windows with a 10-day tolerance, not
  prices) — neither serves prices, so only `execute.py` needed the repair; `query/planners/screen.py`
  reads distinct ISINs per symbol with no window. `query/v4/run.py` `MARKET_TABLES` routes the new tables to the
  read-only market connection. Checked on the live store (read-only): Reliance, ISIN INE002A01018, 22 Dec
  gives **1235.0 from NSE `mkt_nse_full_daily`** (BSE close 1234.4), NSE delivery 3,227,267 shares and BSE
  168,900 shares.
- Already on fed tables, no change: `query/planners/series.py:216` and `query/planners/screen.py:289,581`
  (`mkt_nse_full_daily`), `plugins/data-gather/server/feeds.py:30` and `pilot3/stores.py:1178`
  (`mkt_nse_index_daily`), `query/v4/build_membership.py:648` (`mkt_bse_eq_daily` +
  `mkt_bse_delivery_daily`), `:799` (`mkt_fii_dii_cash`, no source filter).
- Still reading the old full-history NSE table single-exchange (no cross-exchange fallback, not repointed
  because these read 2010-2021 history that `mkt_nse_full_daily` starts only 2019-06-27):
  `query/planners/series.py:85,443,463,503,665,990`, `query/planners/screen.py:688`,
  `query/planners/event.py:176`, `query/planners/ripple.py:559`, `query/planners/compare.py:68`,
  `pilot/premise_audit.py:545`, `agent/tools.py:387`, `ui/dashboard.py:270,315,394`,
  `processing/desk_backtest.py:307`, `processing/attention_ranker.py:254`,
  `processing/composite_screener.py:500`, `ingestion/financially_free_client.py:364`,
  `scripts/build_truth_snapshot.py:158,191`, `scripts/build_flow_snapshot.py:76,90`. They stop at 23 Oct
  2026 for NSE and need a history-aware repoint before use for current dates.
- `index_tri` official NIFTY rows used by `research/flow_events.py` (NIFTY 500) are now supplied by
  `nse_tri`. Manual loads alone leave daily proof outstanding.

### Failure and recovery

On 26 Dec 2026 the morning check included a new feed that the previous evening had never run.
All eight official TRI rows for 23–24 Dec were held from the separate download, without daily
receipts. In `reality_engine/scripts/daily_ingest.py`, `behind` means verification is outstanding.
`verification_issues` gives the reason for each feed/date. A missing receipt shows the number
of matching rows across the feed's tables, including zero. The count cannot prove completeness.
The morning check remains read-only. A missing or damaged original, an unavailable store and a
row mismatch also fail the check.

The evening worker processes the newest due session first. For an older `nse_tri` day without
a receipt, open mark or reusable prepared data, `reality_engine/scripts/daily_store.py` can
reuse the newest verified complete original if all four names cover the older day's entire
check window. Otherwise it requests that day separately. Each date still goes through decoding,
comparison, readback and the regular receipt writer. A conflicting TRI refresh stops the batch
and preserves the previous receipt. Never create a receipt from the store alone.
Regression cases are in `reality_engine/tests/test_daily_nse_tri.py`.

State lives under `D:\RealityEngine\controller\daily_ingest\receipts-v1` by default.
`daily_originals.py` saves each input in `objects/<sha256>` before decoding. Refusals (403/429) stop that
host for the evening across retries. Drive uploads use new immutable hash names. A confirmation records the
remote path and Drive's MD5 after equality with the local digest. Files stay local even after confirmation.
Drive failure leaves the queue pending. Patrol warns at 5 GB. The legacy archive tree is outside this queue.

A damaged stored original is never deleted and never blocks a feed: `preserve` moves the damaged bytes to
`objects/damaged/<sha>-<stamp>`, stores the fresh verified bytes under the content hash, records the repair
in `repairs/<stamp>-<sha>.json`, and the evening status / patrol row (`repaired`, `next`) says so. The 08:00
look and patrol row always show pending Drive files and bytes (`pending`, `pending_bytes`) even after a
failed or killed run, falling back to the local objects queue when `full.json` lacks the counts.

`daily_store.py` checks a whole feed and day, saves its prepared hashes, inserts only missing keys in one
transaction, compares all rows, commits, then writes a receipt with counts and hashes. A different held value
leaves the whole batch untouched and writes `conflicts/<feed>/<session>.json`. Investigate the discrepancy
before any manual correction. A crash after commit reuses the prepared originals and verifies matching rows.
`daily_check.py` rechecks the full run, every due receipt, file digests and row digests. Patrol delivery failure
also fails the run. A diagnostic `--only nse_full,bse_equity,nse_index` can write those feeds and returns 1.
It cannot certify a full run. Exit 2 indicates a limit and 3 a competing daily writer.

`daily_guard.py` gates the Windows worker behind a Job Object. Step deadlines and the 20-minute run limit
cover internal work and subprocesses. The 08:00 check has 3 minutes. Evening attempts share a 1,500,000,000-byte
budget with 64 MB headroom. The meter includes process-tree I/O and allows 8 KiB per attempt for supervisor
bookkeeping. A lost supervisor leaves its budget reserved until the next day. The shared ingestion lock
protects the store. No live job was run during this change.

### 24 December run repair (T-264, branch `daily-repair`)

- **Worker output under `pythonw`.** With no standard output the worker inherited a pipe with no reader
  and ended with 120 whatever it returned. `daily_guard.worker_output` now sends both streams to the file
  named by `DAILY_LOG` (`daily_ingest.run` sets `receipts-v1/worker.log`; past 1 MB it starts again),
  so the supervisor receives the worker's own 0 or 1. With a console nothing changes.
- **Count proof after two page 1 reads.** When a run's last two page 1 reads match but are less than five
  minutes apart, the prior receipt's page 1 is now compared (the documented rule; it was skipped whenever
  the run had two reads). A page 1 that changed within the run still proves nothing from the receipt.
- **Stale pages.** BSE's stale copy of a page was the same when asked again 3 seconds later. A stale page
  after page 1 is now asked its second time after the other pages of the round; the number of asks is
  unchanged. Live, 22 December: 1 of 3 stale pages recovered this way, so it reduces losses and does not
  end them. Completeness rules are unchanged.
- **Results calendar deadline.** Every month-window request now has its own 55-second step (four shared
  one before). A failed feed still does not stop the others. A feed the guard stopped names the killed
  step in its error (`... at fetch bm_eq 01-2027`; `DAILY_TIMED_STEPS`).
- **Announcement budget per run window (replaces "per calendar day" for seconds, below).** Runs started
  before 19:30 share `budget/bse_ann-<date>.json`. A run started from 19:30 to 06:00 counts its 1,200
  seconds in `bse_ann-<evening's date>-evening.json`, so earlier runs cannot use them up. The 600 requests
  stay one cap per calendar date, counted in the date's file. In the evening the newest trading day, read
  first, is not held to the half (600 s, 300 requests) until its first round is over; older open days get
  what is left, at most half each. Pace, timeouts and 403/429 handling are unchanged. Observed other-feed
  time is about 360 s and the upload at most about 215 s, so 1,200 s of announcements fits
  `RUN_SECONDS` (2,400); this is measured, not a proven bound.
- **The highest published count binds every proof.** A receipt's `page1.max_total` now stops a round
  proof as well as a count proof, and the new receipt keeps the larger of the old and new value. A stale,
  shorter list therefore cannot close a day; if BSE really withdraws rows the day stays open and listed.
  Each valid page also writes a higher count at once to `published/bse_ann/<day>.json` (`daily_originals.py`,
  never lowered), and `daily_store.py` reads it: a read that failed after page 1 left no receipt, and its
  count was lost before 24 Dec. A damaged file, or one of another day, fails the feed and stays as it is:
  the day remains open until someone looks at it.
- **Worker crash.** A full run's worker that leaves no patrol result (it crashed, whatever its exit code)
  puts `worker exited N: <last line of worker.log>` in `full.json`, with paths and key-like text removed
  (`daily_ingest.py` cuts everything after `api_key=`, `"token":` and the like),
  and the failure notice is sent; if the failure worker cannot send it, the supervisor does.
- **Self-check on a busy disk.** On 24 December at 20:15 the run ended with "timeout audit results_calendar": the last look at the
  stores had 20 seconds for each feed while tests loaded the disk; the same look took 1 second later. Each feed has 120 now.
- **Slow first file.** BSE took 20.1 seconds to serve the day's delivery file when first asked, just over the 20 second limit, so
  `bse_equity` failed three times. A request in `daily_originals` now waits 35 seconds and a file in `daily_store` 80 (delivery, up to four requests, 155).
- **One odd row no longer refuses a BSE day.** On 24 December SYMBIOTEC's turnover by volume (1,645.88) lay under its low (1,709.90),
  and all 5,039 rows were refused. Up to five rows a day within 10% of the range are stored as printed, when both BSE reports print
  the same totals, and named in the receipt as `average_price_outside_range`; more rows or a wider gap still refuse the day.

### Scratch rehearsal, 23 December

The fixtures and harnesses are in `D:\RealityEngine\controller\command\reviews\daily_round3_1797974973065`
(old six feeds) and `D:\RealityEngine\controller\command\reviews\daily_extend_scratch` (new feeds).
The two market rehearsals used real 21–22 December inputs, scratch tables, simulated patrol, and Drive off.
Times include the supervisor and comparison code. These are process write counts, not physical SSD measurements.

| Rehearsal | Result | Write bytes | Minutes |
| --- | --- | ---: | ---: |
| 21 December, price, delivery and NSE indices | 14,164 rows agreed with the old parsers. Replay added zero. | 6,505,372 | 0.071 |
| Isolated Drive folder, three files | Interrupted before confirmation, retried, three remote MD5 matches, zero pending, originals retained. | 267,687 | 0.485 |
| Missed run, refused NSE archive, recovery on 22 December | Morning stayed failed until recovery. 28,156 rows across both days. Cash figures matched all nine fields on each day. | 12,934,656 | 0.109 |
| Full evening, all 14 feeds, 22 December (`rehearse_full.py`) | Exit 0, 18,778 rows, no errors or behind; 23 December look not missed. Every feed matched live 22 December rows except the named `bse_benchmarks` partial rows, NSE-sourced cash values (equal, live row was Moneycontrol), and BSE announcement symbols richer (770 vs 552 non-null). | 6,079,064 | 0.042 |
| Missed 21 December, evening on 22 December (`rehearse_full.py`) | Morning 21st showed all feeds behind; evening added 37,494 rows for 21 and 22, exit 0, no errors or behind. Both days matched live rows (same three exceptions). | 11,859,238 | 0.033 |

New-feed rehearsal checks used live `CREATE TABLE` SQL copied into scratch stores, with live 18/21
December BSE benchmark anchors for the TRI chain and live `security_master`/`master_companies` BSE symbol
mapping only. Per-feed rows written on 21 and 22 December, against live rows for the same day:

| Feed (table) | 21 Dec runner / live | 22 Dec runner / live |
| --- | ---: | ---: |
| `nse_full` (`mkt_nse_full_daily`) | 3,599 / 3,599 | 3,595 / 3,595 |
| `bse_equity` (`mkt_bse_eq_daily`, `mkt_bse_delivery_daily`) | 5,198 each / 5,198 | 5,102 each / 5,102 |
| `nse_index` (`mkt_nse_index_daily`) | 169 / 169 | 169 / 169 |
| `bse_benchmarks` (`mkt_bse_index_daily`, `index_tri`) | 3 / 152 and 3 / 7 | 3 / 152 and 3 / 7 |
| `cash` (`mkt_fii_dii_cash`) | 1 / 1 (Moneycontrol both) | 1 / 1 (NSE vs live Moneycontrol, values equal) |
| `participant_volume` / `participant_oi` (`mkt_nse_participant`) | 5 / 5 and 5 / 5 | 5 / 5 and 5 / 5 |
| `nse_deals` (`mkt_nse_deals` BULK, BLOCK) | 107 / 107, 0 / 0 | 160 / 160, 6 / 6 |
| `bse_deals` (`mkt_bse_deals` BULK, BLOCK) | 62 / 62, 0 / 0 | 64 / 64, 0 / 0 |
| `nse_pit` (`mkt_nse_pit_filings` equities, SME) | 41 / 41, 2 / 2 | 43 / 43, 10 / 10 |
| `bse_announcements` (`ann`) | 646 / 646 (13 exchange fields equal, symbols 619 vs 429) | 807 / 807 (13 fields equal, symbols 770 vs 552) |
| `corporate_actions` | 1 / 1 | 2 / 2 |
| `results_calendar` (`board_meetings`) | 27 / 27 | 50 / 50 |
| `price_bands` | 3,649 / 3,649 | 3,651 / 3,651 |

The stored cash source on both days remains Moneycontrol. The scratch run used Moneycontrol on the 21st
and NSE on the 22nd. No independent 21 December NSE figure was established. On 23 December a live probe found
`www.nseindia.com` now answers 301 to `www.nseindia.in`; the NSE JSON API requests in `daily_originals.py`
use `www.nseindia.in` with redirects still refused (a live `Exchange.fetch("nse_pit_eq", 21 Dec)` returned
41 rows), while `nsearchives.nseindia.com` still answers 200 directly. `test_daily_ingest.py` has 52 passing
tests; the 17 break-case scripts copied to `daily_extend_scratch/breaktests_ext` all pass against the
extended runner and its 14 feeds. The first supervised run must still verify all live endpoint availability,
live patrol delivery, live database write amplification and the schedule.

### First evening, 23 December 2026: faults and fixes

- **`corporate_actions` blocked the whole run.** `daily_checks.corporate_actions` imported the ingestion
  package inside the open write transaction; that import initialises the database layer, which opened a
  second connection and waited on the run's own lock until the guard killed the run. The record parser is
  now `reality_engine/corporate_actions.py` (pure; no database, network or package import), used by
  `daily_checks.py` and by `ingestion/corporate_actions_client.py`. The only other import inside a write
  transaction is the Moneycontrol decoder in the `cash` check, which loads no database code.
  `tests/test_daily_write_lock.py` runs every feed's real ingest in a fresh process on an invented store
  and fails on any `sqlite3.connect` while the transaction is open.

- **`nse_index` refused a short file.** NSE rewrites `ind_close_all_DDMMYYYY.csv` in the evening. Server
  `last-modified` of the 17, 18, 21 and 22 December files is 23:20 IST (169 names); the 23 December file
  read at 20:00 and 20:40 was last modified 19:50 IST and held 146. The exact 169-name digest is replaced
  by the core list plus `missing_names` (`daily_store.ingest`, `daily_ingest.evening`); see the feed table.

- **`bse_announcements` refused a moving list.** A filing made while ~20 pages were being read changed
  `ROWCNT` and shifted the pages. `daily_originals.Exchange.announcements` and
  `daily_checks.bse_announcements` now de-duplicate by `NEWSID`, accept a rising count and re-read until
  whole (table above). The saved 20:10 pages also show the total falling inside one read (923, 923, 650,
  923, 920, 923, 910 ...): BSE's servers disagree for a while, so a page with a lower total than already
  seen is kept on disk, not used, and asked again (six times). A list that stays shorter (a withdrawn
  filing) is refused and the next run fetches again.

- **One feed could stop all that followed.** A feed that raises was already recorded and passed over; a
  hung one made the guard kill the whole worker, with no later feeds, no receipt and no Drive upload.
  The worker now writes the step it is in to `receipts-v1/running.json`; `daily_ingest.supervise_feeds`
  starts a new worker (at most five) that files that feed under `errors` ("timed out") and runs the rest
  and the upload. A kill outside a feed (the upload itself, the write limit) still ends the run.

- **Running the missed feeds, after review and merge,** from the main checkout. The full run skips feeds
  already verified, fetches the four missed ones, re-reads the previous session's disclosure feeds and
  uploads originals to Drive (`--only` would leave the upload out). Then 10 stored rows per missed feed
  are compared with the originals by `reality_engine/scripts/daily_row_check.py`, which decodes them
  itself (read only; exit 1 on a mismatch or a missing receipt). After 23:20 the NSE index file is whole.

```powershell
python -B -m reality_engine.scripts.daily_ingest
python -B -m reality_engine.scripts.daily_row_check --date 2026-12-23
```

### Repair 4, 23 December: consistent round, seven-day refresh, baseline receipts, isolated tests

Where this differs from the notes below, this holds.

- **BSE round totals.** A round of BSE announcement pages is complete only when every page in it states
  the same total, offsets are disjoint and full, and the number of different ids equals that total. The
  reviewer's 51 / 52 / 51 case (identical page 1 reads, one id missing) is incomplete in both
  `daily_originals.Exchange.announcements` and `daily_checks.bse_announcements`.
- **Seven-day disclosure refresh.** `bse_announcements`, `nse_pit` and `results_calendar` re-read every
  session day of the last seven days each evening: today first, then open days, then closed days. New ids
  are added by refresh; a day never becomes final before seven days. A closed BSE day is
  read whole again (21 requests for a 977-row day): the same total and page 1 do not prove page 2, where a
  replaced or edited filing can sit. If the budget ends first, the day stays open. `late_read` remains in the receipt as a record but no longer stops a refresh.
- **Per-day announcement budget.** The calendar day's 600 requests / 1,200 seconds on disk is shared, and
  one data day may spend at most half of either (300 requests / 600 seconds), recorded under `days` in
  the budget file, so today and open days cannot starve each other.
- **Baseline disclosure receipts.** `audit` requires a verified receipt for each disclosure feed on the
  baseline day (22 December 2026) and every due session day. A missing receipt is behind/open, never
  success, whether or not a database or file exists.
- **Isolated tests.** One autouse fixture in `test_daily_ingest.py` points the runner's home/receipts,
  default DB, Drive remote (stand-in upload), patrol status root and `config.RAW_ROOT` into `tmp_path`,
  intercepts `patrol.py put`, and an audit hook fails any test that writes outside its `tmp_path`. The
  pending-Drive test restores its `subprocess.run` mock. The suite leaves
  `D:/RealityEngine/controller/status/daily-ingest.json` untouched (timestamp proved).

### Daily BSE announcements: closed-day count proof (24 December 2026)

Where this differs from the notes above, this holds.

- **Round or count proof.** `daily_originals.Exchange.announcements` tags every page line with its read
  time (`at`), `run` and session date (`today`). `daily_checks.announcement_verdict` returns the proof used
  (`"round"` or `"count"`) and `daily_store.ingest` writes it to the receipt as `"proof"`. A closed day
  (before `today`; `daily_ingest.evening` passes `today=now.date()` to `ingest`) also completes by
  `"count"` when page 1 was read twice with the same total and ids at least 5 minutes apart
  (`ANN_PROOF_GAP = 300`) or in two runs (the prior receipt keeps the latest page 1 statement as
  `"page1"`), no page states a higher total, and (repair 2 below) the last two page-1 readings agree and
  the stored count equals the latest page 1 total. For the present day only a round counts. A count-complete
  receipt has `"complete": true` and `"proof": "count"`; held rows absent from the stale read are not
  conflicts.
- **Lower-total pages.** A page answering below the round's page 1 total is asked at most twice across
  the whole fetch of the day, across all rounds, not up to six times; the saved requests remain for later
  pages (`reads/bse_ann/` still records every read).
- **Held over total.** More distinct ids held in the store than the stated total is never complete: the
  receipt carries post-write `held`, `seen` and `published`, and `open_items`/`open_text` report
  "more ids held than published" when `held > published`.
- **Changed text under the same id.** BSE rewriting a stored announcement's text later (two Twamev notices
  of 22 December: "Revised" became "Re- revised") keeps the first stored wording unchanged, files the new
  row for that id in `conflicts/bse_announcements/<day>.json` (counted in the refresh receipt's
  `conflicts`), and leaves the day complete once that conflict is reviewed (rename to
  `<day>.reviewed.json`).
- **Tests.** `reality_engine/tests/test_daily_bse_complete.py` uses the two real stored read notes copied to
  `reality_engine/tests/fixtures/daily_bse/` (ids only): 22 December completes by `"count"` (807 held = 707
  read + 100 held extras, page 1 read twice 305 s apart at total 807); 23 December (887 held, 987 stated,
  page 1 985 then 987) is not complete. Also covers 4m59s vs 5m00s, two runs via the prior receipt,
  present-day round-only, a higher page total blocking count, the lower-total retry cap, held 4 > total 3,
  and changed text staying as a reviewable conflict.

### BSE announcements: complete decided after the write (repair 2, 24 December 2026)

Where this differs from the notes above, this holds.

- **Decided once after the write, from stored ids.** `daily_checks.announcement_read` parses pages;
  `daily_store.ingest` inserts the rows, reads the announcement ids for the day back from `ann`, and then
  calls `announcement_verdict` once. Completeness is never decided from held counts before the write.
- **Round.** A structurally valid round (page 1, pages 2..N, page 1 identical in total, ids and stored
  fields; every proof page states the same total with full disjoint offsets; distinct round ids number
  the total), with no page in the read stating a larger total than the round total, the round's ids a
  subset of the stored ids, and stored count equal to the stated total.
- **Count (closed day only).** The last two page-1 readings (or the prior receipt's page 1 and this
  read, in two runs) have the same total and ids and are five minutes or two runs apart; no page or prior
  receipt states a total above the latest page 1 total; latest page 1 ids are stored and stored count
  equals that latest page 1 total. Page-1 totals 2,2,1 are incomplete because the latest total rules and
  the last two differ. A larger total earlier in the same run (51 before a 50-row round) blocks round
  and count completeness for that run. Stored {a,c} with round {a,b} at total 2 stores b, union 3, and
  is incomplete (receipt `held` 3, `published` 2).
- **Missing conflicting ids.** An id with two different texts in the read is held out of the rows; if it
  is not stored after the write the day is incomplete (`reason` "missing conflicting ids") even after its
  conflict file is renamed reviewed.
- **Receipt and open items.** An incomplete BSE receipt carries the post-write stored count as `held`,
  latest page 1 total as `published`, distinct ids seen as `seen`, and why not as `reason`;
  `open_items`/`open_text` surface `reason`. Complete receipts keep post-write `loaded` and no
  `held`/`seen`/`published`.
- **Stale-page cap across rounds.** `daily_originals.Exchange.announcements` keeps one stale counter per page
  for the whole fetch of a day: a page answering below the round's total twice is not asked again (even
  when the floor later falls to zero), and from a page's first stale reply every later request to it,
  whatever it returns, uses one of at most two extra requests; after that the page is finished as it is
  and the day stays incomplete. An honest day with no stale reply makes the same requests as before.
  Explicit refusals (403/429) still stop immediately.
- **Tests.** `test_daily_bse_complete.py` adds divergent ids missing after review, stored {a,c} plus
  round {a,b} at total 2 reporting post-write count, page-1 totals 2,2,1, 51 before a 50-row round, the
  stale cap across rounds (including every later request after the first stale counting, page 1 floor
  falling to zero with 3 requests not 7, and the unchanged honest request count); the real 22 December
  note stays 807 complete by count and 23 December stays 887 of 987 incomplete. `test_daily_ingest.py`'s
  stale-server case now expects {2,3} to stop at 100 rows incomplete under the cap instead of completing.

### Repair 3, 23 December: one success function

Where this differs from the notes below, this holds.

- **One place decides success:** `daily_ingest.verdict`, read fresh from disk each time. The evening run,
  `look`, the 08:00 check and the patrol text all use it. It looks at every due session, any refreshed
  earlier day, every open mark, every unreviewed conflict and the upload queue counted again from
  `objects/`. What cannot be read is a failure with its reason.
- **Open marks** (`receipts-v1/open/<feed>/<day>.json`) are written before a refetch or late read starts and
  removed only by a later complete read, so a failure, kill or deadline leaves the day named.
- **Late reads** now follow Repair 4: every disclosure day in the last seven days is re-read every evening
  (today, open days, then closed days), not once per day.
- **BSE complete** = one whole round (page 1, pages 2..N, page 1) with both page 1 reads identical in total,
  ids and stored fields, every page stating the same total with full disjoint offsets, and the round's
  distinct ids numbering the total; a closed day can also complete by `"count"` (24 December section above).
  The receipt records which proof was used as `"proof"` (`"round"` or `"count"`). An id filed with two values
  is held and filed as a conflict; the others are stored. Conflicts are appended; review by renaming to
  `<day>.reviewed.json` (a second time: `<day>.reviewed2.json`).
- **BSE budget** (20 minutes, 600 requests) is per calendar day on disk (`budget/`), with at most half
  for one data day (Repair 4). A restart or the 23:45 run does not get it back: if 20:00 spends it, the
  late run cannot re-read announcements that day.
- **Incomplete BSE day:** receipt and `look` show seen and published counts; `reads/bse_ann/` keeps the
  ids, totals and time of every page of the incomplete read (written page by page, so a kill leaves it).
  A live read at 22:20-22:45 on 23 December did not close a round: the total grew 970 to 977 while pages
  took up to tens of seconds. Expect such a day to be completed by the next evening's late read.
- **Demerger rows** (applied 24 Dec 2026, 108 rows; undo file `D:/RealityEngine/controller/command/demerger_saved_20261224.json`): `python -B -m reality_engine.scripts.fix_demerger_types` lists them;
  `--apply --saved <file>` changes them in one transaction after saving ids, keys and old types; `--undo
  --saved <file>` reverses. It leaves out any subject naming a merger too (MEGH id 14098). Use this, not
  the SQL below. Before it runs: `identity_build.py` must be the version that protects price steps for
  `DEMERGER` (it is in this branch: a demerger's ex-date open steps down as value leaves, which would
  otherwise be read as a split step). Readers of the type: `identity_build.py` (price-step guard),
  `policy_edge/blind_eval.py` (already treats `DEMERGER` or the word), `pilot/build_t1.py` and
  `pilot3/stores.py` (select split, bonus, buyback only), `build_truth_snapshot.py` (parses the subject),
  `processing/news_explainer.py` and `cli.py` (print it), `db/repository.py` (the type is part of the
  unique key: a legacy reload before the correction adds a second `DEMERGER` row beside the `MERGER` one).

### Board-meeting calendar ISIN, 23 December 2026

- **Rule (`board_meeting_isin.py`).** A value is stored as `board_meetings.isin` only when it is a
  valid ISIN: 12 characters `[A-Z]{2}[A-Z0-9]{9}[0-9]` and the Luhn check digit (`valid_isin`).
  Equities rows keep a valid filed ISIN and store NULL otherwise. SME rows carry NSE's running
  number (81464, 106893694), never a valid ISIN, so `BoardMeetingIsinResolver` takes the ISIN of
  the company that carried that NSE symbol on the day of the notice (`intimated_at` date).
  Assignment needs dated evidence: the notice day lies in an NSE `symbol_isin_history` window of
  this symbol; besides that, the day may be at most 45 days after the end of the symbol's newest
  window only when no other company holds the symbol since. A sole candidate without dates, or
  with a window that starts later, gives NULL. A contradiction check then uses other dated
  sources (BSE windows of the same ISIN, `isin_rekey_log`, a same-company predecessor whose window
  covers the day, with or without its own NSE symbol): if the candidate ISIN did not exist yet on
  that day, the unique same-company predecessor is taken, otherwise NULL. Where no dated
  record names the company on that day, an earlier ISIN is projected only for a ticker that, as far as
  every source knows, has always belonged to one company (same seven-character code such as INE002A, or
  linked by rekey, issuer, BSE code or name); else the answer is NULL with reason `issuer_changed`.
  When a dated window on any exchange names another ISIN of the ticker or company on that day, nothing is
  projected either (`ambiguous_predecessor`). A dated NSE match
  stays when BSE names the same ISIN on that day or the earlier ISIN trades under another NSE symbol then: it
  is a security of its own, such as GATECHDVR beside GATECH. Thus KSOLVES
  2022-06-21 gives `INE0D6I01015` and ABINFRA 2024-11-05 gives `INE00YB01017`; MGEL, WEL and
  SIGMA also take their predecessor ISINs.
- **Both loaders.** `daily_checks.results_calendar` takes the resolver from `daily_store.parse`
  on the daily path; `fetch_board_meetings.py` calls the same `BoardMeetingIsinResolver.resolve`.
  `Table.derived_for=calendar_derived` in `daily_checks.py` marks `board_meetings.isin` as our
  derived column for every segment only when that row's ISIN is not valid (and `industry` always),
  so two different valid ISINs are always a filed conflict while a valid-vs-invalid/empty side
  (running number 81464 → 61574, or a filed value turning empty) is counted `derived_differs`
  and never rewritten. `daily_store.plan` compares derived columns with this two-row rule.
- **One-time repair (`fix_board_meeting_isin.py`).** Dry run is read-only; `--csv FILE` writes the
  old values (all ten old columns plus `new_isin`, NULL as `\N`), `--csv FILE --apply` updates only
  SME rows whose stored value is not a valid ISIN in one transaction, `--csv FILE --undo`
  reverses exactly, and both refuse if the store rows or any column differ from the dry-run CSV.
  A valid stored ISIN is never in the plan and stays byte-for-byte unchanged. Dry run on the live
  store read-only (`python -B -m reality_engine.scripts.fix_board_meeting_isin --db <live>`,
  seed 20261223): **12,574 SME rows: 4,964 get an ISIN; 7,610 stay NULL — 6,178
  window_starts_later, 475 ambiguous, 432 contradicted, 400 outside_window, 111 no_match,
  14 ambiguous_predecessor.** Point 3 changed the answer on 174 rows (predecessor instead of
  NULL/ambiguous). 30 random sample rows with company names printed. The dry run also found 42
  equities rows with the placeholder `IN0000000000` (fails the check digit); the script scopes to
  the 12,574 SME rows and leaves them unchanged. No live store was written by this change.
- **Tests:** `reality_engine/tests/test_daily_ingest_calendar_isin.py` covers check digit and
  shape, valid-vs-valid conflicts on all segments, invalid-side derived differences, dated
  window / 45-day grace, sole candidate abstention, BSE-window and rekey-log contradictions,
  predecessor windows with or without NSE symbol, multiple/no predecessors, symbol reused by
  another company by notice date, a gap between different-company issuers returning NULL while a gap
  within one company still takes its predecessor, renamed company / earlier symbol, CSV old values,
  valid filed SME ISIN retained, apply refusing a changed row, and undo restoring every column.
  Re-run on the live store after the issuer-gap fix: same 12,574 SME rows, 4,964 assigned, 7,610
  empty; no row's answer changed against `f2f266560` (the case is synthetic for tickers whose dated
  windows change issuer across a gap).

### Repair 2, 23 December: stored, complete and usable are three states

Where this differs from the notes above, this holds.

- **Stored** = a verified receipt. **Complete** = `"complete": true` in it. **Usable** = enough for one
  purpose (`daily_store.usable_for_cash`: the index day is stored with Nifty 50 and every core name).
- **Open days.** `full.json`, `look`, the 08:00 check and the patrol row list each stored day that is not
  complete (`incomplete`, with every missing index name in `full.json`). A later run asks it again, the
  same evening or the next, up to 7 days; afterwards it stays listed.
- **Success** needs: nothing behind, errored or incomplete, no unreviewed conflict, every original
  confirmed on Drive (`uploads`: `pending`, `drive_error`, `confirmed`). The 20:00 run therefore exits 1
  while the index file is still the early one. To close a reviewed conflict rename
  `receipts-v1/conflicts/<feed>/<day>.json` to `<day>.reviewed.json`.
- **BSE announcements.** The id is trimmed everywhere (`daily_checks.canonical_id`). A page counts only
  when it holds exactly the rows of its offset; an empty or HTML answer with status 200 is a failure.
  Complete only when the last read is page 1, unchanged in total and ids from the page 1 before, every
  page states the same total with full disjoint offsets, and the distinct ids number the total; a closed
  day also completes by count against held ids (24 December section above). Filing a stored row changed
  later keeps the first wording and files the new one as a reviewable conflict. One run spends at most 20
  minutes and 600 requests on the feed (at most half for one data day, Repair 4); a run and its restarts
  share 40 minutes. The answer keeps every page 1 and a later page only for a row not yet held (every
  answer is still preserved): without that a live read on 23 December passed the 8 MB file limit and
  stored nothing.
- **Corporate actions.** "Demerger" now wins over "merger". Stored rows are unchanged: on 23 December
  109 of 112 `MERGER` rows had a demerger subject (no row would collide on the unique key). Proposed
  correction, not run, needs a current copy of the store first:

```sql
UPDATE corporate_actions SET action_type='DEMERGER' WHERE action_type='MERGER' AND (
  lower(subject) LIKE '%demerger%' OR lower(subject) LIKE '%de-merger%'
  OR lower(subject) LIKE '%de merger%' OR lower(subject) LIKE '%spin off%');
```

- **A late second run** (prepared, **not registered**): the same command at 23:45, after NSE's full
  index file.

```powershell
$action = New-ScheduledTaskAction -Execute "C:\Users\user1\AppData\Local\Programs\Python\Python314\pythonw.exe" `
  -Argument "-m reality_engine.scripts.daily_ingest" -WorkingDirectory "C:\Users\user1\Downloads\Info_Diffusion_Model"
Register-ScheduledTask -TaskName "RealityEngine-DailyIngestLate" -Action $action `
  -Trigger (New-ScheduledTaskTrigger -Daily -At 23:45) `
  -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 1))
```

### Review blockers fixed 23 December 2026 (T-264, branch `daily-ingest`, still disabled)

- **`symbol_isin_history` extension.** Nothing in the daily runner extended it (the only
  extender was the full DROP/rebuild in `build_security_master.py`, run as step 7 of the
  separate `run_eod_market.py`, never as a daily-ingest step), so every NSE window ended
  22 December and price readers silently lost NSE from 23 December. The runner now extends
  it add-only inside the `nse_full`/`bse_equity` transactions (`daily_store.extend_history`):
  one new one-day run row per (exchange, symbol, ISIN) traded that session and not already
  covered — NSE ISINs from the CM file keyed by (symbol, series), BSE from the equity rows.
  Rows are never updated or deleted by the runner. Pairs stay keyed by (symbol, series)
  upstream, share series first; one symbol names one ISIN a day (as in every
  row held), a second one is skipped and named in the receipt as `symbol_second_isin_skipped`. `execute.py` additionally falls back to
  the newest mapping after its run ends (above), so readers do not depend on the extension
  having happened. New listings reach the history only through these daily CM/equity rows.
- **Snapshot mapping fixed 25 December 2026 (`build_truth_snapshot.py`).** `daily_store.extend_history`
  already wrote new listings, renamed symbols, and daily funds/REs into `symbol_isin_history` on listing day,
  but `build_truth_snapshot.py` built `nse_symbol_isin` only from `mkt_nse_eq_daily` (stops 2021-10-29),
  `daily_price_delivery` (stops 2026-10-23, `EQ`/`BE` only), and stale `nse_master` CSVs (2026-10-08),
  never reading `re.symbol_isin_history`. `build_nse_symbol_isin` now reads `re.symbol_isin_history`
  (all valid 12-char `IN*` ISINs) first, `build_px_nse` matches exact dated windows before `ASOF`/`earliest`
  with deterministic company-first tie-breaking (no row duplication), and `px_nse.instrument_kind` labels
  `company`, `fund`, `rights_entitlement`, `partly_paid`, and `other` from the ISIN code itself while keeping
  `entity_id` strictly `INE...01...` (`EQUITY_ISIN_SQL` tightened from `[0-9]{2}` to `01`) so funds, REs, and
  bonds never enter `px_daily` or `entity`. Non-equity rows already
  missing from `symbol_isin_history` (strict exchange proof only, no `daily_price_delivery`) are planned in
  `reality_engine/scripts/plans/new_listing_codes_plan.csv` for `repair_symbol_isin_history.py --apply/--undo`.
- **Resource watchdog reader check.** `reality_engine/scripts/resource_watchdog.py` stops its scan of `ar_facts.db` after 30 s
  and files `monitor_failed`; a cold scan under load once held the whole watchdog for 12 minutes (26 Dec 2026).
- **BSE announcements paging.** The fetch watchdog now resets per page (`step("fetch bse_ann", 55)`
  inside the paging loop in `daily_originals.Exchange.fetch`), each page is preserved to the
  object store as it lands so a retry of one page never loses the others, and a day counts
  whole only when the received rows equal BSE's stated `ROWCNT` on every page (already
  enforced in `daily_checks.bse_announcements`). Redirects are never auto-followed: the BSE
  delivery form post (`follow=True`) walks at most 2 hops by hand, https only, only to
  `beta.bseindia.com`/`www.bseindia.com` (its 302 to BSE's own gross-deliverables ZIP is the
  answer), each hop through the normal request path so a 403/429 is recorded against the
  host that gave it; every other request still refuses redirects.
- **Day lookups on `ann`.** `verified()` now also returns False (behind) instead of raising
  on a timed-out/locked read (`sqlite3.Error`). Cold day scans still need the index:
  the one-time command is `python -B -m reality_engine.scripts.add_bse_ann_dt_tm_index --db <live bse_announcements.db> --execute`
  (prints a dry-run plan without `--execute`; **not run live by this change**). Measured
  23 December on a scratch copy of the live table (2,001,134 rows): build 2.3 s, index
  63.3 MB file growth on a vacuumed copy; the 22 December day query went from a 3.6 s warm
  `SCAN ann` to `SEARCH ann USING COVERING INDEX idx_ann_dt_tm` in ~0.00 s on a fresh
  connection (OS cache warm; a cold-disk timing was not measured).
- **Late disclosures.** `bse_announcements`, `nse_pit` and `results_calendar` are re-fetched
  for each session in the last seven days every evening (Repair 4; originally the previous session on the
  next evening, `daily_store.ingest(..., refresh=True)` from `evening()`): rows published after the 20:00
  fetch (e.g. stamped 23:32) are added by
  exchange id, held rows are never rewritten, and the receipt is rewritten for the enlarged
  day. Stored rows from the old loader are recognised by that id and compared only on
  filed columns: a difference in only our derived columns (`ann.symbol`, PIT minute-truncated
  stamps, `board_meetings.industry` `-`→NULL, and `board_meetings.isin` where the exchange
  filed no valid ISIN — `Table.derived_at` / `Table.derived_for=calendar_derived`) is counted in the receipt
  as `derived_differs`, never a conflict; a difference in a filed column stays a conflict,
  is reported per row in `conflicts/<feed>/<session>.json` and counted in the receipt, and
  new ids are still added. On a normal (non-refresh) ingest any difference still aborts.
  Live-seeded rehearsal 23 December (`rehearse2.py`): refreshing live-stored 22 December
  announcements gave `derived_differs=221`, 0 conflicts, 0 added, every seeded row
  byte-identical; board meetings gave 4 reported filed conflicts (old-loader SME `isin`
  codes differing from the filed ones) with no failure and nothing rewritten — those are
  now `derived_differs` under the board-meeting ISIN repair above, and the stored rows are
  repaired by `fix_board_meeting_isin.py`; a full evening on live-seeded 21 December exited
  0 with `derived_differs=193` on its refresh.
  `look()` also catches `ValueError` from a damaged local original in the pending-Drive
  scan (`pending_summary`), reporting zero pending instead of crashing the 08:00 check.
- **Short files.** A file cut exactly at a line end parses cleanly, so feeds with an
  exchange-stated count already reject it (MTO/CM keys, participant TOTALs, the core
  index names, announcement `ROWCNT`, delivery cross-checks). `price_bands` has no stated count
  and its listed universe is stable, so more than 5% fewer rows than the prior session's
  receipt marks it `short` (`short/price_bands/<session>.json`): the original stays
  preserved, nothing is stored, no receipt. Dealing feeds (`nse_deals`, `bse_deals`,
  corporate actions) legitimately vary by far more than 5% and are exempt.

Scratch evidence: `D:/RealityEngine/experiments/daily_rehearsal_20261223/` (`rehearse.py`,
`run1.json`, `run2.json`, `measure_ann_index.py`). Live fetch, one request at a time, no
refusals, no live store written; scratch stores held live DDL plus copied
`symbol_isin_history`/`security_master`/`master_companies` and the 21 December TRI anchors.

| Evening 22 Dec (scratch) | Rows (receipt loaded) | Seconds run 1 | Seconds run 2 |
| --- | --- | ---: | ---: |
| nse_full | 3,595 | 5.1 | 0.0 |
| bse_equity | 5,102 + 5,102 | 6.8 | 0.1 |
| nse_index / cash | 169 / 1 | 1.6 / 3.3 | 0.0 |
| bse_benchmarks | 3 + 3 (partly, as named) | 5.4 | 0.0 |
| participant_volume / participant_oi | 5 / 5 | 1.6 / 1.6 | 0.0 |
| nse_deals / bse_deals | 160+6 / 64+0 | 3.2 / 3.6 | 0.0 |
| nse_pit (22nd + 21st refresh) | 43+10 (96 with 21st) | 6.4 | 5.0 |
| bse_announcements (22nd + 21st refresh) | 807 (1,453 with 21st) | 56.3 | 21.2 |
| corporate_actions / results_calendar | 2 / 50 | 4.5 / 13.4 | 0.0 |
| price_bands | 3,651 | 1.6 | 0.0 |

Run 1: exit 0, 19,467 rows added, no errors, nothing behind, wall 114.7 s.
Run 2 (same evening repeated): exit 0, **zero rows added**, every table count unchanged
(including `symbol_isin_history` at 11,292 = 10,011 copied + 1,281 added runs), wall 26.6 s
(the previous session's disclosure refresh re-fetch). Scratch `traded_close` for Reliance
on 22 December reads 1235.0 from NSE. Not proven by this rehearsal: the live-store index
build, Drive confirmation, patrol delivery to the real board, and write amplification on
the live stores (scratch stores only).

## Empty-input guard for active readers (25 Dec 2026)

`reality_engine/reader_input_guard.py` refuses empty, whitespace-only, page-header/marker-only text and blank page
pictures before any model call (`NO_TEXT_STATE = "no text on the page"`, `BLANK_IMAGE_STATE = "blank picture"`), while
allowing pages that hold only a number or a short table. Wired into:
- Annual reports: `reality_engine/scripts/ar_queue.py`, `reality_engine/scripts/ingest_annual_reports.py`.
- Calls: `reality_engine/scripts/concall_pilot.py`, `reality_engine/scripts/concall_deepseek.py` (`status='skip_no_text'`).
- Decks: `reality_engine/scripts/extract_deck_figures.py` (not `subq_deck_archive.py`: docs/DECK_READER.md, "Blank slides"), `reality_engine/scripts/ocr_fill.py` (OCR skips blank images with `BLANK_IMAGE_STATE`; `--classify` skips only when both image and OCR text fail, counting skips in `skipped` / `skipped_empty`), `reality_engine/scripts/deck_local_read.py` (`label_page` and `ask` skip blank/marker-only batches and print `skipped` in the run summary).
- News prices: `reality_engine/scripts/extract_news_prices.py` (`deepseek_points` and `harvest` filter empty/marker-only residue before the Go call and count skips in `deepseek_skipped`).
- Observations (deck, AR, call): `reality_engine/v2/observations.py` (`process_window`, `process_page`).
- Material events, claims and policy: `reality_engine/research/filing_events.py`, `reality_engine/research/driver_claims.py`, `reality_engine/scripts/policy_register.py`.

Tests: `reality_engine/tests/test_reader_input_guard.py` (red-first, fake gateways that fail if called).

## Asking annual reports (25 Dec 2026)

A model asks the extracted annual-report facts through `reality_engine/scripts/ar_ask.py` (five read-only tools; test `reality_engine/tests/test_ar_ask.py`): arguments, reply fields and limits in `docs/AR_ASK.md`.

## Results calendar for the liquid cohort (25 Dec 2026)

`reality_engine/scripts/results_calendar.py` builds and refreshes the quarterly results calendar (`build` / `refresh --out DIR`) for a cohort CSV (default `D:/RealityEngine/experiments/cohort_10cr_20261224.csv`, `period_end = 2026-12-31`), reading SQLite stores strictly via `reality_engine.db.readonly.connect_ro` unless `refresh --fetch-nse` is explicitly passed.

- **Identity resolution**: matches `direct_isin`, `isin_chain` (`BoardMeetingIsinResolver._company_isins`), unique 7-char Indian issuer prefix (`IN[EF][A-Z0-9]{4}`, rescuing pre-split equity and NCD ISINs), and `NULL` SME ISINs via dated `symbol_isin_history` windows (`sih_null_isin_resolved`). Never matches reused tickers blindly.
- **Period & results guard**: requires financial-results text in `purpose` or `description`, requires `meeting_date > period_end`, rejects explicit non-target quarter-end notices (e.g. delayed Sep-30 filings), and picks the latest `intimated_at` on rescheduled meetings (recording `is_rescheduled` and `earlier_dates`).
- **Status and dates**: `announced` (`board_meetings`), else `expected, not announced` from the same quarter a year earlier (`prior_board_meetings` -> `prior_results_xbrl` (`period_end` within 5 days) -> `prior_bse_announcements` (indexed `DT_TM`)), else `unscheduled_no_prior` with no date. `date_kind` is `announced` or `expected`. An expected date is last year's date on the same weekday (`shift_one_year`), with `window_earliest` / `window_latest` over that and every year held (6 back, same sources). A guess on a Sunday or weekday holiday moves to the nearest trading day or Saturday (earlier on a tie); `moved_from` keeps the original.
- **`seal_by`** (for forecasts): the last trading-day close (15:30 IST) before the announced date, or before `window_earliest` when expected. Trading days come from `reality_engine/data/exchange_calendar.json`. Empty without a date, and once the release table says the figures are out, whatever the state.
- **Period guard**: the quarter named by `first_release.parse_period_ends` ("quarter ended 30-Sep-2026", "Q2 FY27") decides; bare dates decide only when it finds none.
- **Already released (`T-266`)**: `first_release.load_table()` once, then `release_window(..., table=)` for the ISIN and its company's other ISINs (`--release-table` to override). Only `usable` sets status `released`; `wide`, `text_only`, `none` are shown in `release_state`. No table or an empty one: `release_check_status = "pending_first_release_table"`, never active. Summary adds `release_states` and `release_table_latest_evidence` (how fresh the table is).
- **Outputs**: atomic `calendar.csv` (includes `first_public_at`, `reaction_start`, `release_source`, `release_state`, `date_kind`, `window_earliest`, `window_latest`, `moved_from`, `seal_by`), `calendar_summary.json`, `calendar_summary.md`, and append-only `refresh_log.jsonl` (with `stale_warning` when `board_meetings.intimated_at` lags `as_of` by > 3 days).
- **Daily task template**: `reality_engine/scripts/install_results_calendar_task.ps1` defines hidden task `RealityEngine-ResultsCalendar` (20:30 IST, `-CheckOnly` / `-Remove`, not registered live here), invoking `"$ScriptPath"` directly under `-X utf8 -I -B` (so isolated mode works without `PYTHONPATH`; `results_calendar.py` bootstraps the repo root onto `sys.path`).
- **Tests**: `reality_engine/tests/test_results_calendar.py`.

## January live path: results, releases and returns of the day (T-266, 26 Dec 2026)

One command, every evening at 21:00, after the 20:00 daily ingest, from the project root:

```powershell
C:\Users\user1\AppData\Local\Programs\Python\Python314\pythonw.exe -B -m reality_engine.scripts.january_daily
```

Windows task `RealityJanuaryDaily` runs it daily at 21:00 (registered 27 December, after a hand run that added 35 filings and passed all five steps). Steps of `reality_engine/scripts/january_daily.py`, each with a receipt and log under `D:\RealityEngine\controller\january_daily\runs\<time>\` (`last.json` is the newest verdict; patrol row `january-daily`; exit 1 when any step failed):

| Step | Code | Writes | Needs |
| --- | --- | --- | --- |
| results filings | `daily_results.py` | `results_xbrl.db` (`filings`, `facts`, `filings_isin`, add only) | - |
| BSE corporate actions | `january_daily.py` | `raw_market/bse_corpact/january_reconciled.json` | - |
| price side file | `price_tail.py` | `reality_engine/data/research/price_tail.duckdb` | BSE actions |
| release table | `build_first_release.py` | `reality_engine/data/research/first_release.csv.gz` | the two above |
| results calendar | `results_calendar.py refresh` | `D:\RealityEngine\results_calendar` | release table |

- **Results filings.** Original preserved and confirmed on Drive before the insert (one `rclone copy` and one listing per run); one transaction with read-back; receipt in `controller\daily_results\receipts`; `daily_results --undo <receipt>` removes exactly what that run added. The list is asked from the last complete run less 7 days, so late and revised filings come in. A file listed on both boards must agree apart from letter case (seen live on 27 December: company name and revision month). It keeps its own receipts and is not a `daily_ingest` source: a peak day has hundreds of files, more than the ingest's run time and fixed source list allow. `parse_nse_results_xbrl.py` (`filing_row`, `integrated_meta`) and `resolve_results_isin.py` (`resolve_row`) are shared with the hand loader, which was incremental (skips held files) and not scheduled: the last hand run was 23 December 01:11. NSE lists every revision without a broadcast time, so revisions are held without one, as before.
- **Price side file.** `price_tail` runs the steps of `build_truth_snapshot.build` (new arguments `since`, `export`) in memory on the rows from 200 days before 1 December and keeps the days from 1 December: about 5 MB at first, 31 MB after seven months, instead of an 11 GB rebuild. Against the full rebuild of 26 December every share-day from 1 June, 1 August and 1 December is equal (700,659 share-days from 1 June, 0 differences). Its date stops at the last session with passing, closed `nse_full`, `bse_equity`, `corporate_actions`, `nse_tri` and `bse_benchmarks` receipts, and it exits 1 when behind. A change to an action dated before 1 December needs a new price file.
- **Scoring.** `python -B -m reality_engine.scripts.price_tail prices --from <entry> --to <end> --out prices.csv [--ids isins.txt]` writes `date,id,close` for `forecast_cli outcome`: total-return closes on one basis, plus the total-return benchmarks. Take both dates of an event from one export.
- **Staleness.** Every output carries its data-through date (`meta` of the side file, `data_through` in `summary.json`, `release_data_through` in the calendar summary, `to` in the results receipt). `research/freshness.py` refuses data more than one due session old.

### January daily review (T-266)
`daily_results.py` requires a stable page count and matching metadata per filename. Its strict
`parse_nse_results_xbrl.py` path rejects damaged XML, conflicting symbols, issuers and current
periods. Refused entries remain missing for retry. Synthetic cases in `test_january_review.py`
and `test_january_path.py` use well-formed XML for successful downloads.
Undo in daily_results.py takes the latest active receipt for the same database, once, newest first. After an interrupted undo, rerun ingestion. test_january_review.py covers replay and ordering.
`first_release.py` excludes day-only stamps from proof. Live `results_calendar.py` refresh
requires a fresh non-empty release table and current meeting notices before replacement.
Explicit as-of replay remains separate. `january_daily.py` clears old success at start and
reports launch failures and expired calendars. Checks in `test_january_review.py`.

At 21:00 `price_tail.py` includes today's due session. A missing interior session refuses
publication. `test_january_path.py` and `test_january_review.py` check receipts and compare
a synthetic side file with a full rebuild after a late dividend and an ISIN change.
daily_results.py writes a pending undo set before commit and publishes complete coverage only after read-back. Repeated filenames on one board fail pagination. test_january_review.py simulates interrupted publication and a repeated page.
`parse_nse_results_xbrl.py` preserves missing broadcast and dissemination times as null
when NSE supplies only a date. `january_daily.py` refreshes the BSE ex-date range from
23 December throughout the January trial into one replaceable file. Outstanding originals
fail that step. `test_january_review.py` covers a 17-day delay and a pending upload.

## Latest filings into search (loaded 28 December 2026, 06:10; daily step wired 28 December 2026)

Daily fetches do not write `corporate_documents`, `raw_documents`, `document_chunks` or
`intelligence_fts`, so calls and presentations filed after September were not searchable.
`reality_engine/scripts/load_latest_filings.py`:

- `load STAGING.db --db STORE.db [--apply]`: dry run without `--apply`. Loads staging rows with
  status `ok`, one document per PDF, chunks of at most 2,000 characters with the page number,
  company by BSE code, with ISIN and symbol as they were on the filing day
  (`symbol_isin_history`). Unmapped codes are listed, not guessed. The same text filed twice by one
  company on one day is loaded once. Committed 100 documents at a time (other writers wait only 5 s); a re-run after
  a failure adds the rest and nothing twice. `corporate_documents` keeps the master-row ISIN. A filing shared by two share classes is filed under the first one only.
- `check --db STORE.db --ann bse_announcements.db`: exit 1 when the newest searchable transcript
  or presentation is more than 2 days older than the newest announced one, when the announcement
  feed itself is more than 4 days old, or when over 10% of the last 30 days' filings have no text.

Loaded 28 December after two NO-GO reviews and a GO: 2,831 documents, 95,429 chunks, 23 filings
unmapped. Full text only, no dense embeddings. Test: `reality_engine/tests/test_load_latest_filings.py`.

### Daily fetch, load and check (in `daily_ingest.py`)

`reality_engine/scripts/daily_ingest.py` now runs latest filings as its own step in a full evening
run (`--only` diagnostics still skip it), after the market feeds and before the Drive upload and
final verdict:

- **Fetch** (`load_latest_filings.fetch_new`): reads the same BSE announcement selection as the
  hand load from `bse_announcements.db` since `2026-10-01`, newest first, and requests only
  attachments not already searchable in the store and not already settled (`ok`, `notice only`,
  `needs OCR`, `garbled`, `scan: needs OCR`) in the staging file
  `receipts-v1/latest_filings/staging.db`. PDFs are downloaded in memory through
  `daily_originals.Exchange.attachment` (AttachLive then AttachHis; a 403/429 sets the same daily
  host refusal marker and stops), text is extracted with PyMuPDF and each filing is committed in
  its own transaction (quality flags as the hand load). At most `FILINGS_LIMIT = 150` filings per
  run; one shared `FILINGS_SECONDS = 600` deadline covers fetch, load and check (the fetch leaves `FILINGS_RESERVE = 200` seconds, at most a third of the budget, for load and check; fetch stops at the
  limit or deadline, load stops between 100-document batches at the deadline, and a stage whose
  deadline is already spent is skipped and reported; the rest waits for the next run).
- **Load**: calls the loader with `--apply` (same 100-document transactions); a power cut or kill
  resumes from the staged rows and already-searchable files are never loaded twice.
- **Check**: runs `check(..., max_lag=2)` with the run date; a failure, fetch/load exception, or
  timeout is recorded in the receipt at `receipts-v1/receipts/latest_filings/<session>.json`
  (`feed`, `session`, `checks` passed/failed, `ok`, counts and check lines) and written to
  `full.json`, the `latest_filings` verdict and the `daily-ingest` patrol row (`blocker`/`next`).
  Check uses the same announcement selection as fetch (including transcript headlines under
  `SUBCATNAME 'General'`), filters `ann` by `DT_TM` so SQLite uses `idx_ann_dt_tm`, dedupes recent
  attachment names in Python, and closes both read-only connections. A failed step does not stop
  the other feeds, the Drive upload or the report. A guard timeout uses `running.json`
  (`latest_filings/<session>`), so the restarted worker skips it and reports the timeout instead
  of hanging the run.

The step reports STALE today (10 of 98 presentations and 7 of 43 transcripts have no text), so
the status board will show `latest filings ...: check: STALE ...` until OCR/quality gaps close.
Not done: OCR for image decks, dense embeddings.
Symbol search follows a company across its ISIN changes through `symbol_isin_history` and
same-issuer ordinary-equity rekeys in `isin_rekey_log`: retrieval uses the whole same-issuer
ordinary-equity chain regardless of `as_of` or the date window, because archived chunks are stored
under newer ISINs; time is enforced by each row's own dates. Resolved ISINs filter the FTS pool and
dense seed before selection, a `date_to` after the last day of `symbol_isin_history` is accepted,
and a symbol reused by another company is never merged. With `as_of`, only symbol aliases and the
anchor company are capped at that day and later rows are hidden; undated searches keep chunks with
an empty ISIN unless any resolved alias or ISIN belongs to a reused symbol, while dated searches
require history proof instead of `master_companies`
(`plugins/reality-data/tests/test_search_docs.py`).

Tests: `reality_engine/tests/test_load_latest_filings.py` (selection/fetch resume, rerun adds
nothing, classification, General-headline transcript selection and shared load deadline) and
`reality_engine/tests/test_daily_ingest.py` (daily step loads and rerun adds nothing, failed check
reported on the board while another feed still loads, fetch failure does not stop other steps and
resumes, shared step deadline skips load/check and load deadline skips check, attachment refusal
persists).

## Retired worker routes (T-327, 5 Dec 2026)

Workers start only through T3 Code (`delegate_task`: claudeAgent, opencode, antigravity). Deleted: `plugins/agy-worker`
(including `server/agy_worker_mcp.py` and `server/agy_tools_mcp.py`), `plugins/gemini-worker`, `plugins/gemini-web`,
`plugins/agy-workers-pane`, `plugins/dsh-workers-pane` and `.tools/dsh-workers-pane`. The agy event parser now lives in
`reality_engine/answer/agy_call.py`. `plugins/dsh-worker` is unregistered but stays until the data-feed runner moves out.
