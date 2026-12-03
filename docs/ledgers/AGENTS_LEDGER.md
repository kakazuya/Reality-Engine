# Full ledger of `AGENTS.md` (never trimmed)

`AGENTS.md` is the short copy every session loads; it is condensed to fit its size cap. This file keeps every line ever added (`+`) or removed (`-`) there, with date, branch and author, oldest first (Shivam, 26 Nov 2026). Earlier full wording of the rulings: `docs/rulings/RULINGS_full_2026-11-08.md`.

## 2026-08-23T02:22:11+05:30 | kakazuya | b5ffc13e Reality Engine: bottom-up relational & causal Indian-equity platform
```diff
+# Reality Engine — Agent & Developer Guide
+Reality Engine is an Indian-equity intelligence platform combining bottom-up market microstructure data, quantitative factor screening, forensic solvency validation, dynamic corporate distillation, causal macro knowledge graphs, and LLM agent orchestration.
+---
+## 1. System Architecture & Directory Map
+```
+btask01/
+├── reality_engine/
+│   ├── db/                 # SQLite WAL schema, indexes, FTS5 virtual tables, repository layer
+│   │   ├── schema.py       # Table definitions, triggers, and migrations
+│   │   └── repository.py   # Query API & atomic persistence helpers
+│   ├── ingestion/          # Data feeds with resilient parsing & offline fallbacks
+│   │   ├── master_sync.py  # NSE & BSE scrip list synchronizer (ISIN anchor)
+│   │   ├── nse_client.py   # NSE Full Bhavcopy, deliverable volume, PIT insider trades
+│   │   ├── bse_client.py   # BSE Bhavcopy, corporate filings, announcements
+│   │   ├── fundamentals_client.py # Quarterly/annual financials & balance sheet metrics
+│   │   ├── financially_free_client.py # Advance/decline & market breadth aggregator
+│   │   └── telegram_client.py # Thread listener with mock/offline fallback mode
+│   ├── processing/         # Analytics, quantitative screening, and causal reasoning
+│   │   ├── technical_engine.py    # Rolling SMAs, RSI(14), delivery spike ratios
+│   │   ├── fundamental_engine.py  # YoY/QoQ revenue & PAT acceleration scores
+│   │   ├── composite_screener.py  # Multi-factor ranker & strict solvency gating
+│   │   ├── distillation_engine.py # EAV + JSON business cyclicality & supply chain parameters
+│   │   ├── causal_engine.py       # Recursive multi-hop causal graph traversal
+│   │   ├── macro_simulator.py     # Macro policy shock propagation & impact matrix
+│   │   ├── ocr_engine.py          # RapidOCR / DirectML image & document text extractor
+│   │   └── document_parser.py     # PDF & presentation parser with section chunking
+│   ├── pipeline/           # End-to-end operational pipelines
+│   │   ├── phase1_runner.py       # Ingestion, computation, and checkpoint audit runner
+│   │   ├── backfill.py            # Historical Bhavcopy session backfiller
+│   │   ├── panic_monitor.py       # Market drawdown & crisis bargain absorption scanner
+│   │   └── inbox_runner.py        # Local inbox PDF/image scanning & indexing
+│   ├── search/             # Hybrid lexical & vector retrieval
+│   │   └── hybrid_search.py       # LanceDB dense vector embeddings + SQLite FTS5 fallback
+│   ├── agent/              # High-context AI agent orchestration & deterministic tools
+│   │   ├── schemas.py             # Pydantic structured data contracts
+│   │   ├── tools.py               # Deterministic quantitative & causal tools
+│   │   └── orchestrator.py        # Multi-thesis daily alpha synthesizer
+│   ├── reporting/          # Multi-format output exporters
+│   │   └── writer.py              # JSON, Markdown, and HTML report generator
+│   ├── ui/                 # Interactive financial terminal
+│   │   └── dashboard.py           # Streamlit 6-tab analytical web application
+│   ├── tests/              # Comprehensive test suite
+│   ├── cli.py              # Unified CLI entry point
+│   └── config.py           # Paths, PRAGMAs, API headers, and thresholds
+├── .kilo/
+│   ├── command/            # Project slash commands (/test, /bootstrap, /dashboard, etc.)
+│   ├── agent/              # Specialized agents (quant-analyst, macro-graph, pipeline-tester)
+│   ├── setup-script.ps1    # Agent Manager worktree setup (PowerShell)
+│   ├── setup-script.sh     # Agent Manager worktree setup (POSIX)
+│   ├── run-script.ps1      # Agent Manager run/dashboard trigger (PowerShell)
+│   ├── run-script.sh       # Agent Manager run/dashboard trigger (POSIX)
+│   └── kilo.jsonc          # Project configuration & schema
+```
+---
+## 2. Core Workflows & Operational Commands
+### A. Testing & Verification
+Execute the test suite to verify ingestion, screening, causal reasoning, agent synthesis, and UI contracts:
+```bash
+# Run all unit tests
+python -m unittest discover -s reality_engine/tests -p "test_*.py"
+# Run a specific test module
+python -m unittest reality_engine.tests.test_phase1
+python -m unittest reality_engine.tests.test_quant_hardening
+python -m unittest reality_engine.tests.test_agent_and_reporting
+python -m unittest reality_engine.tests.test_cli_and_dashboard
+```
+### B. Bootstrap & Data Ingestion
+Initialize the database, ontologies, and historical market data:
+```bash
+# 1. Seed dynamic parameter ontologies and canonical causal graph nodes
+python reality_engine/cli.py seed-ontologies
+# 2. Synchronize master company directory across NSE and BSE
+python reality_engine/cli.py sync-master
+# 3. Backfill 25 historical Bhavcopy sessions
+python reality_engine/cli.py backfill --days 25
+# 4. Run full Phase 1 pipeline (Ingestion + Screening + Top 200 checkpoint)
+python reality_engine/cli.py run-phase1 --days 25 --top 200 --workers 8
+# 5. Audit Top 200 data completeness checkpoint
+python reality_engine/cli.py verify-checkpoint
+```
+### C. Visual Dashboard Workflow
+Launch the interactive Streamlit dashboard:
+```bash
+python reality_engine/cli.py dashboard --port 8501 --host localhost
+# Web interface available at http://localhost:8501
+```
+### D. Quantitative Screening & Alpha Generation
+```bash
+# Screen top 20 candidates in Nifty 200
+python reality_engine/cli.py screen --universe nifty200 --top 20
+# Scan for panic/crisis bargain candidates (drawdown absorption)
+python reality_engine/cli.py screen --crisis
+python reality_engine/cli.py monitor-panic
+# Synthesize daily high-conviction alpha theses and export JSON/MD/HTML reports
+python reality_engine/cli.py run-daily-alpha --universe nifty200 --top 20 --top-theses 5
+# Inspect full intelligence dossier for a single stock
+python reality_engine/cli.py inspect-stock HAL
+```
+### E. Macro Causal Graph & Shock Simulation
+```bash
+# Trace downstream transmission walk from a macro/policy node
+python reality_engine/cli.py trace-causal-chain --node UNION_BUDGET_2026_RAIL_CAPEX --max-hops 3
+# Simulate shock propagation across sectors and companies
+python reality_engine/cli.py simulate-macro-shock --shock COMMODITY_CRUDE_OIL --sector ALL
+```
+### F. Inbox Ingestion & Concall Search
+```bash
+# Process research reports and charts from reality_engine/data/inbox/
+python reality_engine/cli.py process-inbox
+# Search concall transcripts and investor presentations (hybrid lexical + vector)
+python reality_engine/cli.py search-concall --query "order book capex margin guidance" --symbol TITAGARH
+```
+---
+## 3. Key Design Rules & Conventions
+1. **Permanent ISIN Anchor**: All equity records, price history, and fundamentals must link to `master_companies.isin`. Tickers change, demerge, or rename; ISINs remain immutable.
+2. **SQLite WAL Persistence**: Database operations use WAL mode (`PRAGMA journal_mode = WAL;`) with 64 MB memory cache and busy timeout. Maintain transactional integrity.
+3. **Graceful Fallbacks**:
+   - Vector search falls back from LanceDB to SQLite FTS5 when embeddings are unavailable.
+   - OCR falls back to PyMuPDF text extraction when GPU/RapidOCR is absent.
+   - Market breadth falls back to local NSE Bhavcopy aggregation when external web services are unavailable.
+4. **Strict Solvency Gate**: Stocks with promoter pledge $> 15\%$, interest coverage $< 2.5\times$, or debt-to-equity $> 1.5\times$ must be filtered out before thesis synthesis.
+5. **Deterministic Agent Tools**: Agent orchestrators must rely on typed Pydantic tools (`reality_engine/agent/tools.py`) rather than unconstrained free-text generation.
+6. **No Git Stash in Worktrees**: In Agent Manager worktree workflows, never use `git stash` across checkouts as stashes are globally shared.
```

## 2026-08-24T01:32:11+05:30 | kakazuya | e0258aca Phase 1 Slice 1a: Validate postgres_schema (countries→financial_metrics, pgvector 1536, visual, prun
```diff
-Reality Engine is an Indian-equity intelligence platform combining bottom-up market microstructure data, quantitative factor screening, forensic solvency validation, dynamic corporate distillation, causal macro knowledge graphs, and LLM agent orchestration.
+Reality Engine — Fundamental Reality Engine is a top-down Indian-equity intelligence platform prioritizing qualitative business moats and policy tailwinds before financial validation. It fuses macro/geopolitical stability, industry secular growth, business-model archetype & moat quantification (Moat=0.25*SC+0.25*NE+0.20*CA+0.20*IA+0.10*ES), policy Expected Net Impact (ENI=Severity×Probability), and recursive ripple DAG causal transmission (PN=∏Pi, MN=RawN×PN×β, S=|MN|×20/(1+ln(1+Lag))) with secondary ROIC>WACC / FCF validation, multimodal ingestion (Budget/RBI/Concall audio/YouTube via yt-dlp+Whisper), and pgvector hybrid RAG.
-│   ├── db/                 # SQLite WAL schema, indexes, FTS5 virtual tables, repository layer
-│   │   ├── schema.py       # Table definitions, triggers, and migrations
-│   │   └── repository.py   # Query API & atomic persistence helpers
-│   ├── ingestion/          # Data feeds with resilient parsing & offline fallbacks
+│   ├── db/                 # PostgreSQL + pgvector + SQLite WAL (migration), FTS5, repository
+│   │   ├── schema.sql      # SQLite WAL (legacy) + new PG DDL: business_model_profiles, moat_evaluations, geographic_exposure, regulatory_political_risks, raw_documents, document_chunks (VECTOR 1536), macro_events, ripple_effects (self-ref DAG)
+│   │   ├── postgres_schema.sql # Fundamental Reality Engine DDL (countries, industries, companies, business_model_profiles, moat_evaluations, raw_documents, document_chunks ivfflat, macro_events, ripple_effects PN/MN/S, financial_metrics)
+│   │   └── repository.py   # Query API & atomic persistence (moat_score GENERATED, ENI, ripple CTE)
+│   ├── ingestion/          # Multimodal feeds with yt-dlp+Whisper & layout PDF parsing
-│   │   ├── fundamentals_client.py # Quarterly/annual financials & balance sheet metrics
+│   │   ├── fundamentals_client.py # Quarterly/annual financials & balance sheet metrics → peer_financial_metrics
-│   │   └── telegram_client.py # Thread listener with mock/offline fallback mode
-│   ├── processing/         # Analytics, quantitative screening, and causal reasoning
+│   │   ├── telegram_client.py # Thread listener with mock/offline fallback mode
+│   │   ├── youtube_transcriber.py # yt-dlp + Whisper (local) + RapidOCR DirectML diarization (budget/RBI/Concall MP4) — RX 6700 XT, no cloud
+│   │   └── pdf_ingestor.py      # Layout-aware PyMuPDF/Marker for Budget/Economic Survey
+│   ├── processing/         # Analytics, moat/ripple quantification, and causal reasoning
-│   │   ├── fundamental_engine.py  # YoY/QoQ revenue & PAT acceleration scores
-│   │   ├── composite_screener.py  # Multi-factor ranker & strict solvency gating
+│   │   ├── fundamental_engine.py  # YoY/QoQ revenue & PAT acceleration scores → financial_metrics
+│   │   ├── composite_screener.py  # Top-down ranker: moat≥3.5 + policy score≥0 + ROIC>WACC (secondary)
+│   │   ├── moat_scorer.py         # Moat=0.25*SC+0.25*NE+0.20*CA+0.20*IA+0.10*ES, width/trajectory
+│   │   ├── policy_engine.py       # ENI=Severity(±5)×Prob, regulatory_political_risks aggregator
-│   │   ├── causal_engine.py       # Recursive multi-hop causal graph traversal
+│   │   ├── causal_engine.py       # Recursive CTE ripple_chain: PN=∏Pi, MN=RawN×PN×β, S=|MN|×20/(1+ln(1+Lag))
-│   │   └── document_parser.py     # PDF & presentation parser with section chunking
+│   │   └── document_parser.py     # PDF & presentation parser with section chunking → document_chunks pgvector
-│   │   └── inbox_runner.py        # Local inbox PDF/image scanning & indexing
+│   │   └── inbox_runner.py        # Local inbox PDF/image scanning & indexing → raw_documents
-│   │   └── hybrid_search.py       # LanceDB dense vector embeddings + SQLite FTS5 fallback
+│   │   └── hybrid_search.py       # pgvector cosine ivfflat + LanceDB + SQLite FTS5 fallback
-│   │   ├── schemas.py             # Pydantic structured data contracts
-│   │   ├── tools.py               # Deterministic quantitative & causal tools
-│   │   └── orchestrator.py        # Multi-thesis daily alpha synthesizer
+│   │   ├── schemas.py             # Pydantic structured data contracts (MacroEventExtraction: PrimaryConsequence/RippleConsequence recursive)
+│   │   ├── tools.py               # Deterministic quantitative & causal tools (moat, ENI, ripple CTE)
+│   │   └── orchestrator.py        # Top-down multi-thesis daily alpha synthesizer (Industry→Moat→Policy→ROIC)
-2. **SQLite WAL Persistence**: Database operations use WAL mode (`PRAGMA journal_mode = WAL;`) with 64 MB memory cache and busy timeout. Maintain transactional integrity.
-3. **Graceful Fallbacks**:
-   - Vector search falls back from LanceDB to SQLite FTS5 when embeddings are unavailable.
-   - OCR falls back to PyMuPDF text extraction when GPU/RapidOCR is absent.
-   - Market breadth falls back to local NSE Bhavcopy aggregation when external web services are unavailable.
-4. **Strict Solvency Gate**: Stocks with promoter pledge $> 15\%$, interest coverage $< 2.5\times$, or debt-to-equity $> 1.5\times$ must be filtered out before thesis synthesis.
-5. **Deterministic Agent Tools**: Agent orchestrators must rely on typed Pydantic tools (`reality_engine/agent/tools.py`) rather than unconstrained free-text generation.
-6. **No Git Stash in Worktrees**: In Agent Manager worktree workflows, never use `git stash` across checkouts as stashes are globally shared.
+2. **PostgreSQL + pgvector Primary, SQLite WAL Fallback**: Production uses PG `postgres_schema.sql` with `vector 1536 ivfflat`; local dev retains WAL `PRAGMA journal_mode = WAL` with 64 MB cache. Maintain transactional integrity.
+3. **Top-Down Funnel Priority**: `Industry secular_growth_score≥4 → Moat total_moat_score≥3.5 + trajectory Stable/Expanding → Policy agg ENI≥0 → ROIC>WACC` `reality_engine/agent/tools.py` must screen in this order; never bottom-up price-only.
+4. **Quantification Rubric (PDF spec)**: `Moat = 0.25*SC+0.25*NE+0.20*CA+0.20*IA+0.10*ES (0-5)` `v_wide_moat_candidates`; `ENI = Severity(±5)×Prob(0-1)` `regulatory_political_risks.net_impact_score` GENERATED; `PN=∏Pi` `MN=RawN×PN×β` `S=|MN|×20/(1+ln(1+Lag))` `ripple_effects` recursive CTE `reality_engine/db/postgres_schema.sql:5` — log scores verbatim from extraction, not prose.
+5. **Graceful Fallbacks**:
+   - Vector search: pgvector `ivfflat cosine` → LanceDB → SQLite FTS5 when embeddings unavailable.
+   - OCR: RapidOCR DirectML → PyMuPDF text extraction when GPU absent.
+   - Market breadth: external web → local NSE Bhavcopy aggregation.
+6. **Strict Solvency Gate (Secondary)**: After moat/policy, filter `promoter pledge >15% OR interest_coverage <2.5× OR D/E >1.5×` before thesis synthesis.
+7. **Multimodal Attribution**: Every `raw_documents` record must store `source_url`, `published_date`, `fiscal_period`; `document_chunks` must retain `timestamp_start_sec/_end_sec` for audio/video diarization via `youtube_transcriber.py` `yt-dlp+Whisper`.
+8. **Deterministic Agent Tools**: Agent must call typed Pydantic tools `MacroEventExtraction{PrimaryConsequence{second_order_effects:[RippleConsequence]}}` `reality_engine/agent/schemas.py` — never free-text graph creation.
+9. **No Git Stash in Worktrees**: In Agent Manager worktree workflows, never use `git stash` across checkouts as stashes are globally shared.
```

## 2026-08-31T15:22:35+05:30 | kakazuya | 10fb07ee feat: Method C content classifier (100% F1) for PPT disambiguation, instrument classifier, industry_
```diff
-Reality Engine — Fundamental Reality Engine is a top-down Indian-equity intelligence platform prioritizing qualitative business moats and policy tailwinds before financial validation. It fuses macro/geopolitical stability, industry secular growth, business-model archetype & moat quantification (Moat=0.25*SC+0.25*NE+0.20*CA+0.20*IA+0.10*ES), policy Expected Net Impact (ENI=Severity×Probability), and recursive ripple DAG causal transmission (PN=∏Pi, MN=RawN×PN×β, S=|MN|×20/(1+ln(1+Lag))) with secondary ROIC>WACC / FCF validation, multimodal ingestion (Budget/RBI/Concall audio/YouTube via yt-dlp+Whisper), and pgvector hybrid RAG.
+Reality Engine — Fundamental Reality Engine is a **dense-substrate, all-peers ensemble** Indian-equity intelligence platform with **continuous self-correction**. It ingests a lot of data (price, financials, concalls/PPT/Vahan/MF/RBI/Budget/PIB/YouTube) but does NOT reason over raw inside the limited LLM context window — raw is kept only as audit trail / replay source. Every signal is **quantized into a dense feature substrate**, then reasoned over by a competing ensemble of peer lenses (FF5 is one peer among many, not the trunk). Decisions are revisable continuously: the market-closed window is used to densely process/reason whatever data exists, even if incomplete — that is the stock-prediction ballgame. Multimodal ingestion (Budget/RBI/Concall audio/YouTube via yt-dlp+Whisper) and pgvector hybrid RAG feed the substrate, not the decision context directly.
-│   │   ├── postgres_schema.sql # Fundamental Reality Engine DDL (countries, industries, companies, business_model_profiles, moat_evaluations, raw_documents, document_chunks ivfflat, macro_events, ripple_effects PN/MN/S, financial_metrics)
-│   │   └── repository.py   # Query API & atomic persistence (moat_score GENERATED, ENI, ripple CTE)
+│   │   ├── postgres_schema.sql # Fundamental Reality Engine DDL (countries, industries, companies, business_model_profiles, moat_evaluations, raw_documents, document_chunks ivfflat, macro_events, ripple_effects PN/MN/S, financial_metrics, model_explainer_rankings, lens_activation_log, pruning_decay_config)
+│   │   ├── delivered_filings.py  # DELIVERED (normalized) filings/price/financial facts vs raw_documents (audit/replay) separation — raw is never the decision context
+│   │   └── repository.py   # Query API & atomic persistence (moat_score GENERATED, ENI, ripple CTE, model rankings, dense substrate promotion)
+│   │   ├── headless_fetcher.py # Headless (no-browser) fetch of Vahan/MF/RBI/PIB/Budget aux feeds → raw_documents (no GPU needed)
-│   ├── processing/         # Analytics, moat/ripple quantification, and causal reasoning
-│   │   ├── technical_engine.py    # Rolling SMAs, RSI(14), delivery spike ratios
+│   ├── processing/         # Analytics, distillation, ensemble, self-correction & causal reasoning
+│   │   ├── technical_engine.py    # Rolling SMAs, RSI(14), delivery spike ratios (cutoff excludes plain noise)
-│   │   ├── composite_screener.py  # Top-down ranker: moat≥3.5 + policy score≥0 + ROIC>WACC (secondary)
+│   │   ├── financial_validator.py # Financial figure sanity/validation before dense-substrate promotion
+│   │   ├── business_profiler.py   # Builds business_model_profiles archetype/recurrence/pricing_power
+│   │   ├── composite_screener.py  # All-peers weighted ensemble ranker (FF5 + quality/policy/supply lenses), NOT top-down-only
-│   │   ├── distillation_engine.py # EAV + JSON business cyclicality & supply chain parameters
+│   │   ├── distillation_engine.py # EAV + JSON business cyclicality & supply chain parameters → DENSE SUBSTRATE
+│   │   ├── distillation_pruner.py # Raw→dense promotion + decayed-signal pruning helper
+│   │   ├── vision_engine.py       # Multimodal vision-language extraction (slides/charts/tours) → visual_evidence_artifacts
+│   │   ├── pruning_engine.py      # Raw→dense promotion, decay λ; OWNS prune_decayed_signals(); structural-milestone (is_structural_milestone=1, T½ INF) survival
-│   │   └── document_parser.py     # PDF & presentation parser with section chunking → document_chunks pgvector
+│   │   ├── document_parser.py     # PDF & presentation parser with section chunking → document_chunks pgvector
+│   │   ├── event_graph.py         # (planned — Task 15/16) Transient event-graph spawner: parse %/date/exceptions, 2nd-order fwd/back supply chain
+│   │   ├── ensemble_ranker.py     # (planned — Task 15/16) Per-stock/sector/geo/time+conditions + investor-majority model_explainer_rankings
+│   │   ├── eod_corrector.py       # (planned — Task 15/16) Continuous self-correction: EOD price+FII/DII+event batch, per-scrip learned noise floor
+│   │   └── structural_theories.py # (planned — Task 15/16) Abstraction for permanent priors (profit-jump spotting, cheap-value traps); concept already defined in pruning_decay_config.is_structural_milestone, not a separate module yet
-│   │   ├── phase1_runner.py       # Ingestion, computation, and checkpoint audit runner
+│   │   ├── phase1_runner.py       # Ingestion, distillation to dense substrate, and checkpoint audit runner
-│   │   ├── schemas.py             # Pydantic structured data contracts (MacroEventExtraction: PrimaryConsequence/RippleConsequence recursive)
-│   │   ├── tools.py               # Deterministic quantitative & causal tools (moat, ENI, ripple CTE)
-│   │   └── orchestrator.py        # Top-down multi-thesis daily alpha synthesizer (Industry→Moat→Policy→ROIC)
+│   │   ├── schemas.py             # Generalized Pydantic lens contracts (MacroEventExtraction, AdjacentPossibleExtraction, VideoIntelligenceExtraction, any lens)
+│   │   ├── tools.py               # Deterministic quantitative & causal tools (moat, ENI, ripple CTE, ensemble rank, event-graph)
+│   │   └── orchestrator.py        # Multi-lens thesis synthesizer (dense substrate → peer ensemble → transient graph → MoE ranking → correction loop)
-Execute the test suite to verify ingestion, screening, causal reasoning, agent synthesis, and UI contracts:
+Execute the test suite to verify ingestion, distillation, ensemble screening, causal reasoning, self-correction, agent synthesis, and UI contracts:
+python -m unittest reality_engine.tests.test_new_funnel
-# 4. Run full Phase 1 pipeline (Ingestion + Screening + Top 200 checkpoint)
+# 4. Run full Phase 1 pipeline (Ingestion + Distillation to dense substrate + Top 200 checkpoint)
-# 5. Audit Top 200 data completeness checkpoint
+# 5. Audit Top 200 data completeness checkpoint (DELIVERED facts + dense substrate)
-### D. Quantitative Screening & Alpha Generation
+### D. All-Peers Ensemble Screening & Alpha Generation
-# Screen top 20 candidates in Nifty 200
-python reality_engine/cli.py screen --universe nifty200 --top 20
+# Screen top 20 candidates via ALL-PEERS weighted ensemble (FF5 + quality/policy/supply lenses)
+python reality_engine/cli.py screen --universe nifty200 --top 20 --ensemble
-# Synthesize daily high-conviction alpha theses and export JSON/MD/HTML reports
-python reality_engine/cli.py run-daily-alpha --universe nifty200 --top 20 --top-theses 5
+# Synthesize daily high-conviction multi-lens thesis and export JSON/MD/HTML reports
+python reality_engine/cli.py run-daily-alpha --universe nifty200 --top 20 --top-theses 5 --ensemble
-# Inspect full intelligence dossier for a single stock
+# Inspect full intelligence dossier for a single stock (dense substrate + rankings)
-### E. Macro Causal Graph & Shock Simulation
+### E. Transient Event-Graph & Causal Reasoning
+# Spawn a transient event-graph (e.g. US tariff removal): parse %/date/exceptions, 2nd-order fwd/back supply chain
+python reality_engine/cli.py spawn-event-graph --event US_TARIFF_TEXTILE_RELIEF --max-hops 3
+# Inspect per-stock/sector/geo + investor-majority model rankings
+python reality_engine/cli.py rank-models --symbol HAL --investor-majority FII
+```
+### F. Continuous Self-Correction (EOD + Event)
+```bash
+# EOD correction batch: EOD price + FII/DII + major event → re-rank lenses, mutate embeddings, update substrate
+python reality_engine/cli.py correct-eod --universe nifty200
+# Event-driven correction (material news only, NOT intraday noise)
+python reality_engine/cli.py correct-event --event US_TARIFF_TEXTILE_RELIEF
+# Show learned per-scrip noise floors
+python reality_engine/cli.py noise-floor --symbol TITAGARH
-### F. Inbox Ingestion & Concall Search
+### G. Inbox Ingestion & Concall Search
+# Headless fetch of auxiliary feeds (Vahan/MF/RBI/PIB) without a browser
+python reality_engine/cli.py fetch-headless --feeds vahan,mf,rbi,pib
-2. **PostgreSQL + pgvector Primary, SQLite WAL Fallback**: Production uses PG `postgres_schema.sql` with `vector 1536 ivfflat`; local dev retains WAL `PRAGMA journal_mode = WAL` with 64 MB cache. Maintain transactional integrity.
-3. **Top-Down Funnel Priority**: `Industry secular_growth_score≥4 → Moat total_moat_score≥3.5 + trajectory Stable/Expanding → Policy agg ENI≥0 → ROIC>WACC` `reality_engine/agent/tools.py` must screen in this order; never bottom-up price-only.
-4. **Quantification Rubric (PDF spec)**: `Moat = 0.25*SC+0.25*NE+0.20*CA+0.20*IA+0.10*ES (0-5)` `v_wide_moat_candidates`; `ENI = Severity(±5)×Prob(0-1)` `regulatory_political_risks.net_impact_score` GENERATED; `PN=∏Pi` `MN=RawN×PN×β` `S=|MN|×20/(1+ln(1+Lag))` `ripple_effects` recursive CTE `reality_engine/db/postgres_schema.sql:5` — log scores verbatim from extraction, not prose.
-5. **Graceful Fallbacks**:
+2. **PostgreSQL + pgvector Primary, SQLite WAL Fallback**: Production uses PG `postgres_schema.sql` with `vector 1536 ivfflat`; local dev retains WAL `PRAGMA journal_mode = WAL` with 64 MB cache. Maintain transactional integrity. **Delivered (normalized) facts** live in `business_model_profiles` / `financial_metrics` / `model_explainer_rankings`; **raw_documents** are audit/replay only.
+3. **All-Peers Ensemble (FF5 is one peer, not the trunk)**: Every perspective that explains even a tiny movement competes for weighting. Must-have lens families: (a) Factor/Statistical peers — FF5 (market, SMB, HML, RMW, CMA) + any mathematical/probabilistic lens; (b) Macro/Policy-change peer — `regulatory_political_risks`, `macro_events`, `countries`; (c) Business-quality / barriers / cashflow-machine peer — `business_model_profiles` + `moat_evaluations`; (d) Supply-chain / industry-linkage peer — `ripple_effects` fwd/back + `geographic_exposure` criticality/severity. Order-flow/behavioural lenses are deferred but plug in as additional competing peers. Cutoffs on price/volume exclude plain noise.
+4. **Dense Substrate vs Raw**: Raw price/volume/financials/concalls/aux cannot be reasoned over raw (context-window bound at 1000 decisions/hr). Quantize every ingested signal into the dense substrate (`company_distilled_parameters`, `business_model_profiles`, `macro_events`, `ripple_effects`, `model_explainer_rankings`) *before* it influences a thesis. Raw is retained for provenance, re-distillation, event replay. Event nuance (% reduction, effective date, exceptions, conditional vs blanket) is quantized into the substrate, not left in prose. `pruning_engine.py` governs raw→dense promotion.
+5. **Continuous Self-Correction (EOD + Event)**: Decisions are not taken when markets are closed, so reason heavily on available data then. Correction cadence = **EOD price + FII/DII + major event** (NOT intraday 99% noise). Maintain a **per-scrip learned noise floor** (volatility/liquidity adaptive), not a global hard cutoff — anything above a scrip's own floor is fair game. Each EOD/event batch re-ranks peer lenses, mutates embeddings, updates the dense substrate; reasoning is always revisable.
+6. **Structural Theories Never Pruned + Per-Stock/Regime Rankings**: `STRUCTURAL_THEORY` milestones (e.g. profit-jump spotting, cheap-value traps) carry `is_structural_milestone=1`, half-life INF — permanent priors, never decayed. Model rankings are conditional, not absolute: store **per stock / sector / geography / time+conditions + investor-majority type** (promoter/FII/DII/retail) since the dominant explainer differs by who drives price. Schema: `model_explainer_rankings(stock_id, sector_id, geo_id, regime_tag, investor_majority, lens_family, p_value, explain_power, rank)` + `pruning_decay_config.is_structural_milestone`.
+7. **Competitive Embedding Survival + MoE Temperature**: Embeddings compete brain-like — best explainers rise, losers decay (`explanation_weight` ↑/↓). Sparse MoE gating fires only some pathways per ask (transformer sparse activation); a **temperature** parameter controls explore (pathway mutations test alternate decision trees) vs exploit (consolidate winners). Log `lens_activation_log(temperature, fired_lenses)` for audit.
+8. **Graceful Fallbacks**:
-6. **Strict Solvency Gate (Secondary)**: After moat/policy, filter `promoter pledge >15% OR interest_coverage <2.5× OR D/E >1.5×` before thesis synthesis.
-7. **Multimodal Attribution**: Every `raw_documents` record must store `source_url`, `published_date`, `fiscal_period`; `document_chunks` must retain `timestamp_start_sec/_end_sec` for audio/video diarization via `youtube_transcriber.py` `yt-dlp+Whisper`.
-8. **Deterministic Agent Tools**: Agent must call typed Pydantic tools `MacroEventExtraction{PrimaryConsequence{second_order_effects:[RippleConsequence]}}` `reality_engine/agent/schemas.py` — never free-text graph creation.
-9. **No Git Stash in Worktrees**: In Agent Manager worktree workflows, never use `git stash` across checkouts as stashes are globally shared.
+   - Aux feeds: headline browser scrape → `headless_fetcher.py` no-browser fetch when GUI blocked.
+9. **Multimodal Attribution**: Every `raw_documents` record must store `source_url`, `published_date`, `fiscal_period`; `document_chunks` must retain `timestamp_start_sec/_end_sec` for audio/video diarization via `youtube_transcriber.py` `yt-dlp+Whisper`.
+10. **Deterministic Agent Tools (Generalized Pydantic Lenses)**: Agent must call typed Pydantic tools for ANY lens — `MacroEventExtraction{PrimaryConsequence{second_order_effects:[RippleConsequence]}}`, `AdjacentPossibleExtraction{...}`, `VideoIntelligenceExtraction{...}` — never free-text graph/lens creation. `reality_engine/agent/schemas.py` is the contract source; `repository.py` persists transactionally.
+11. **Strict Solvency Gate (Secondary)**: After ensemble ranking, filter `promoter pledge >15% OR interest_coverage <2.5× OR D/E >1.5×` before thesis synthesis.
+12. **No Git Stash in Worktrees**: In Agent Manager worktree workflows, never use `git stash` across checkouts as stashes are globally shared.
```

## 2026-09-21T03:07:29+05:30 | kakazuya | 6ccb6803 feat: local GPU intelligence (ONNX DML embeddings, Bonsai lens backend) + resource efficiency (npy v
```diff
+│   │   ├── substrate_hygiene.py   # Trust layer: quarantines test/demo/synthetic-ISIN rows, reports structural degradation (constant features, template-less policy coverage); owns substrate_quarantine
+│   │   ├── peer_graph.py          # Analog peer graph: precomputed nearest neighbours over quantified substrate with feature-signal gating, per-pair coverage, drivers and anchor baselines; owns company_peer_graph/company_peer_features/company_peer_runs
-python -m unittest reality_engine.tests.test_new_funnel
+python -m unittest reality_engine.tests.test_derived_substrate
+python -m unittest reality_engine.tests.test_peer_graph_and_hygiene
+### H. Substrate Trust & Analog Peers
+```bash
+# Materialize the quarantine key set and print the degradation report
+# (test fixtures, demo seeds, synthetic-ISIN companies; constant features, etc.)
+python -m reality_engine.scripts.run_substrate_hygiene
+# Precompute analog nearest neighbours over the dense substrate (structural families)
+python -m reality_engine.scripts.run_peer_graph --top-k 20
+python -m reality_engine.scripts.run_peer_graph --dry-run    # gate report only, no writes
+```
+Both scripts print an `ALL CHECKS PASSED` block and are idempotent. Read peers back with
+`peer_graph.neighbours(conn, "TITAGARH")` — every row carries similarity, coverage, shared
+families, the anchor's baseline (so `lift` is interpretable) and the features that drove the match.
+13. **Trust Layer Before Substrate Reads**: Any consumer that presents substrate rows to an inference model (analysis, dossier, brief, ranking) must first exclude rows keyed in `substrate_quarantine` (test fixtures, `PHASE5_DEMO_*` seeds, `INE_AUTO*` synthetic ISINs) and exclude the `*_demo` / `seed_*_demo` tables wholesale. Quarantine never deletes source rows; it is re-materialized idempotently by `substrate_hygiene.apply()`. Degradation counts (constant features, template-less policy coverage, single-country geo splits, unconditional `regime_tag='*'` rankings) are *reported alongside* answers, never hidden — they state how much of the answer the substrate can actually support. `peer_graph.py` applies the same rule: it drops near-constant features instead of weighting them, refuses to emit neighbours when fewer than `MIN_ACTIVE_FEATURES` survive gating (recording the refusal in `company_peer_runs`), and never imputes a missing feature to zero.
```

## 2026-10-10T04:35:02+05:30 | kakazuya | 2b915140 chore: framework/state docs, market-data fetchers, diffusion study scripts; drop old task notes
```diff
+> **Read `tasks/FRAMEWORK.md` first.** It is the authority file (set by Shivam, 2026-10-08) and overrides this guide wherever they disagree: cash-only long book, risk limits, benchmark, proof rules, and the order of work. Live status and next steps are in `tasks/STATE.md`. Moat / ENI / ripple seeds are set aside until a tested strategy beats them. Note: rule 1 below ("ISINs remain immutable") is wrong in practice. ISINs change on splits and face-value changes, so price history needs an ISIN-history map.
```

## 2026-10-24T13:34:26+05:30 | kakazuya | 7a72e649 fix(reality-data): answer the MCP handshake before warming; lifecycle log; docs state the live stora
```diff
-Reality Engine — Fundamental Reality Engine is a **dense-substrate, all-peers ensemble** Indian-equity intelligence platform with **continuous self-correction**. It ingests a lot of data (price, financials, concalls/PPT/Vahan/MF/RBI/Budget/PIB/YouTube) but does NOT reason over raw inside the limited LLM context window — raw is kept only as audit trail / replay source. Every signal is **quantized into a dense feature substrate**, then reasoned over by a competing ensemble of peer lenses (FF5 is one peer among many, not the trunk). Decisions are revisable continuously: the market-closed window is used to densely process/reason whatever data exists, even if incomplete — that is the stock-prediction ballgame. Multimodal ingestion (Budget/RBI/Concall audio/YouTube via yt-dlp+Whisper) and pgvector hybrid RAG feed the substrate, not the decision context directly.
+Reality Engine — Fundamental Reality Engine is a **dense-substrate, all-peers ensemble** Indian-equity intelligence platform with **continuous self-correction**. It ingests a lot of data (price, financials, concalls/PPT/Vahan/MF/RBI/Budget/PIB/YouTube) but does NOT reason over raw inside the limited LLM context window — raw is kept only as audit trail / replay source. Every signal is **quantized into a dense feature substrate**, then reasoned over by a competing ensemble of peer lenses (FF5 is one peer among many, not the trunk). Decisions are revisable continuously: the market-closed window is used to densely process/reason whatever data exists, even if incomplete — that is the stock-prediction ballgame. Multimodal ingestion (Budget/RBI/Concall audio/YouTube via yt-dlp+Whisper) and hybrid dense + FTS5 search (NumPy vector indexes) feed the substrate, not the decision context directly.
-│   ├── db/                 # PostgreSQL + pgvector + SQLite WAL (migration), FTS5, repository
-│   │   ├── schema.sql      # SQLite WAL (legacy) + new PG DDL: business_model_profiles, moat_evaluations, geographic_exposure, regulatory_political_risks, raw_documents, document_chunks (VECTOR 1536), macro_events, ripple_effects (self-ref DAG)
-│   │   ├── postgres_schema.sql # Fundamental Reality Engine DDL (countries, industries, companies, business_model_profiles, moat_evaluations, raw_documents, document_chunks ivfflat, macro_events, ripple_effects PN/MN/S, financial_metrics, model_explainer_rankings, lens_activation_log, pruning_decay_config)
+│   ├── db/                 # SQLite (WAL) live databases + FTS5, repository (no PostgreSQL is installed or used)
+│   │   ├── schema.sql      # SQLite DDL (live): business_model_profiles, moat_evaluations, geographic_exposure, regulatory_political_risks, raw_documents, document_chunks, macro_events, ripple_effects (self-ref DAG)
+│   │   ├── postgres_schema.sql # UNUSED: Postgres DDL kept for reference only; nothing runs on it (countries, industries, companies, business_model_profiles, moat_evaluations, raw_documents, document_chunks ivfflat, macro_events, ripple_effects PN/MN/S, financial_metrics, model_explainer_rankings, lens_activation_log, pruning_decay_config)
-│   │   ├── document_parser.py     # PDF & presentation parser with section chunking → document_chunks pgvector
+│   │   ├── document_parser.py     # PDF & presentation parser with section chunking → document_chunks (SQLite) + FTS5
-│   │   └── hybrid_search.py       # pgvector cosine ivfflat + LanceDB + SQLite FTS5 fallback
+│   │   └── hybrid_search.py       # legacy search (LanceDB/bge + FTS5); the live search is plugins/reality-data/server/search_docs.py
-2. **PostgreSQL + pgvector Primary, SQLite WAL Fallback**: Production uses PG `postgres_schema.sql` with `vector 1536 ivfflat`; local dev retains WAL `PRAGMA journal_mode = WAL` with 64 MB cache. Maintain transactional integrity. **Delivered (normalized) facts** live in `business_model_profiles` / `financial_metrics` / `model_explainer_rankings`; **raw_documents** are audit/replay only.
+2. **Storage (live, 2026-10-24)**: everything runs on local files, no database server. SQLite in WAL mode holds the live data: `equity_intelligence.db` (main: companies, prices, filings, flows, policy, substrate, `document_chunks` + FTS5), `ar_facts.db`, `deck_figures.db`, `concall_facts.db`, `results_xbrl.db`, `bse_announcements.db` (all in `reality_engine/data/`). A dated read-only DuckDB snapshot (`data/snapshots/truth_<date>.duckdb`) holds adjusted prices and point-in-time research tables for backtests and scans. Embeddings are NumPy index folders, one model per folder (`vector_index_nemotron8b` = Nemotron-3-Embed-8B, 4096-d, transcripts/decks/announcements/macro; `vector_index_qwen8b_ar` = Qwen3-8B annual reports, partial; `vector_index` = old bge-small). PostgreSQL/pgvector was the original design but was never installed; `postgres_schema.sql` is reference only, and pgvector could not index 4096-d vectors anyway. Read data through the `reality-data` MCP tools. **Delivered (normalized) facts** live in `business_model_profiles` / `financial_metrics` / `model_explainer_rankings`; **raw_documents** are audit/replay only.
-   - Vector search: pgvector `ivfflat cosine` → LanceDB → SQLite FTS5 when embeddings unavailable.
+   - Search (`reality-data` `search_docs`): dense NumPy index (Nemotron 8B) + FTS5 lexical; FTS5 only when the dense index or query embedding is unavailable (paid query embedding needs `REALITY_DATA_ALLOW_PAID_EMBED=1`).
```

## 2026-10-24T20:39:31+05:30 | kakazuya | 147eaa66 feat(db): connect_ro with per-statement timeout + temp_store=MEMORY; insider date flags; raw_documen
```diff
-2. **Storage (live, 2026-10-24)**: everything runs on local files, no database server. SQLite in WAL mode holds the live data: `equity_intelligence.db` (main: companies, prices, filings, flows, policy, substrate, `document_chunks` + FTS5), `ar_facts.db`, `deck_figures.db`, `concall_facts.db`, `results_xbrl.db`, `bse_announcements.db` (all in `reality_engine/data/`). A dated read-only DuckDB snapshot (`data/snapshots/truth_<date>.duckdb`) holds adjusted prices and point-in-time research tables for backtests and scans. Embeddings are NumPy index folders, one model per folder (`vector_index_nemotron8b` = Nemotron-3-Embed-8B, 4096-d, transcripts/decks/announcements/macro; `vector_index_qwen8b_ar` = Qwen3-8B annual reports, partial; `vector_index` = old bge-small). PostgreSQL/pgvector was the original design but was never installed; `postgres_schema.sql` is reference only, and pgvector could not index 4096-d vectors anyway. Read data through the `reality-data` MCP tools. **Delivered (normalized) facts** live in `business_model_profiles` / `financial_metrics` / `model_explainer_rankings`; **raw_documents** are audit/replay only.
+2. **Storage (live, 2026-10-24)**: everything runs on local files, no database server. SQLite in WAL mode holds the live data: `equity_intelligence.db` (main: companies, prices, filings, flows, policy, substrate, `document_chunks` + FTS5), `ar_facts.db`, `deck_figures.db`, `concall_facts.db`, `results_xbrl.db`, `bse_announcements.db` (all in `reality_engine/data/`). A dated read-only DuckDB snapshot (`data/snapshots/truth_<date>.duckdb`) holds adjusted prices and point-in-time research tables for backtests and scans. Embeddings are NumPy index folders, one model per folder (`vector_index_nemotron8b` = Nemotron-3-Embed-8B, 4096-d, transcripts/decks/announcements/macro; `vector_index_qwen8b_ar` = Qwen3-8B annual reports, partial; `vector_index` = old bge-small). PostgreSQL/pgvector was the original design but was never installed; `postgres_schema.sql` is reference only, and pgvector could not index 4096-d vectors anyway. Read data through the `reality-data` MCP tools. **Delivered (normalized) facts** live in `business_model_profiles` / `financial_metrics` / `model_explainer_rankings`; **raw_documents** are audit/replay only. Agents query `equity_intelligence.db` and the other SQLite stores through `reality_engine.db.readonly.connect_ro` (or the `reality-data` tools), never a bare `sqlite3.connect`; keep statements bounded and never run correlated subqueries or unindexed `GROUP BY` over `document_chunks`. Subagents have no wall-clock cap in dsh 0.2.1: a parent must `interrupt_agent` a child that has run over 15 minutes (steering cannot reach a child stuck inside a tool call).
```

## 2026-10-28T01:42:40+05:30 | kakazuya | 2c0d6148 docs: GOLDEN RULE (banks -> gap analysis -> schema -> pilot -> >=95% questions -> full chunk/embed) 
```diff
+> **GOLDEN RULE (Shivam, 2026-10-28). Nobody breaks it, nobody forgets it.**
+> The order of work is fixed:
+> 1. **Raw data gathered.** This is mostly done. Fetches of originals may continue.
+> 2. **Question banks finalised.** They must cover every way an investor asks:
+>    - Shivam's 30 questions, as fixed regressions;
+>    - the 300 variations, the 300 open questions and the 200 ripple questions;
+>    - the Reddit-mined bank, including a technical quarter.
+>
+>    Then run the overlap and gap analysis across all of them.
+> 3. **Schema designed so that every question can be answered from the data we hold.** Every gap gets closed by a table or field, or is marked NOT IN DATA with a reason.
+> 4. **Pilot** on a sample for each doc type, built to that schema.
+> 5. **Re-run every question on the pilot.** At least **95% must be answered** (NOT IN DATA counts only where the data truly doesn't exist), and the pilot must pass the checklist (tags, point in time, search speed, precision).
+> 6. **Only then the full run: chunking, then re-embedding.**
+>
+> No full chunking, tagging, embedding or loading of any dataset before step 5 passes. Details are in `tasks/NEXT_SESSIONS_PLAN_2026-10-27.md` and `tasks/QUERY_TEMPLATES_2026-10-27.md`.
```

## 2026-10-28T01:44:52+05:30 | kakazuya | 895153e2 docs: AGENTS golden rule points to the external append-only decision log
```diff
-> No full chunking, tagging, embedding or loading of any dataset before step 5 passes. Details are in `tasks/NEXT_SESSIONS_PLAN_2026-10-27.md` and `tasks/QUERY_TEMPLATES_2026-10-27.md`.
+> No full chunking, tagging, embedding or loading of any dataset before step 5 passes. Every decision and every deviation is appended, dated, to `D:RealityEngineplansDECISION_LOG.md` (also on `gdrive:InfoDiffusion_archive/plans`). Read it at the start of every session. Details are in `tasks/NEXT_SESSIONS_PLAN_2026-10-27.md` and `tasks/QUERY_TEMPLATES_2026-10-27.md`.
```

## 2026-10-28T01:45:08+05:30 | kakazuya | 4d478951 docs: fix decision-log path in AGENTS
```diff
-> No full chunking, tagging, embedding or loading of any dataset before step 5 passes. Every decision and every deviation is appended, dated, to `D:RealityEngineplansDECISION_LOG.md` (also on `gdrive:InfoDiffusion_archive/plans`). Read it at the start of every session. Details are in `tasks/NEXT_SESSIONS_PLAN_2026-10-27.md` and `tasks/QUERY_TEMPLATES_2026-10-27.md`.
+> No full chunking, tagging, embedding or loading of any dataset before step 5 passes. Every decision and every deviation is appended, dated, to `D:\RealityEngine\plans\DECISION_LOG.md` (also on `gdrive:InfoDiffusion_archive/plans`). Read it at the start of every session. Details are in `tasks/NEXT_SESSIONS_PLAN_2026-10-27.md` and `tasks/QUERY_TEMPLATES_2026-10-27.md`.
```

## 2026-10-28T02:30:12+05:30 | kakazuya | d23a7624 docs: decision 8 adopted (sector labels), single merged master bank is the only approval
```diff
->    Then run the overlap and gap analysis across all of them.
+>    Then run the overlap and gap analysis across all of them, and merge them into ONE deduplicated master bank. Shivam approves only that master bank, never a single bank on its own.
+>    Sector labels follow decision 8 (adopted 2026-10-28): our own label from segment revenue first, BSE as separate coarse columns, resolve by ISIN never symbol. The full list is in the plan doc.
```

## 2026-10-31T13:53:08+05:30 | kakazuya (Wolf) | 711898f7 documentation rule: one live STATE, pack reads it, rule in every worker brief, gate on main
```diff
+> **DOCUMENTATION RULE (Shivam, 2026-10-31, strict).** Any work that is touched goes into the documentation in the same change, for Claude and for dsh workers on both laptops. `tasks/STATE.md` is the one live state: short, current, overwritten in place. Update every doc that states what changed, and remove or archive stale copies to `tasks/archive/`: an old copy beside a new one is a defect. Check any number taken from a doc against the repo or stores. `.git/hooks/pre-commit` (`reality_engine/scripts/doc_gate.py`) refuses a merge on `main` without `tasks/STATE.md`, and a code commit on `main` without a doc.
```

## 2026-11-01T05:03:34+05:30 | kakazuya (Wolf) | 40c2e8dd hp worker hp-20261101T035009-ab1d74
```diff
+---
+## 4. Raw Data Families on `D:\RealityEngine\raw`
+`reality_engine/config.py` sets `RAW_ROOT` from `REALITY_RAW_ROOT` (default `D:\RealityEngine\raw`) and `raw_dir(source)` creates one folder per family. Raw files are the audit/replay copy (rule 4), and `reality_engine/raw_store.py` content-addresses identical bytes. `plugins/dsh-worker/jobs.yaml` schedules the daily fetchers. **This HP worker has no `D:` copy**, so the file counts and volumes below are the dated 27-31 Oct task-record measurements, not re-counted here; they are marked where they matter. Before this section AGENTS.md named none of these families; only task docs and `tasks/STATE.md` named a few.
+| Family | What it holds | Written / read by |
+|---|---|---|
+| `raw_market/` | Exchange API and bhavcopy dumps, one file per day/month/window: NSE CM/full bhavcopy + delivery, BSE bhavcopy + deliverables, index closes, participant OI/volume, FII derivative stats, SME, PIT/SAST/corporate-action/bulk-block-short/results-XBRL JSON and CSV, plus `masters/`, board meetings, `mc_fiidii/`. | `fetch_market_raw.py`, `fetch_nse_api_raw.py`, `load_market_raw.py`; daily jobs in `jobs.yaml`. |
+| `bhavcopy/` | Legacy NSE/BSE bhavcopy backups (`BHAVCOPY_DIR`): `sec_bhavdata_full_DDMMYYYY.csv`, `ind_close_all_DDMMYYYY.csv`, `BhavCopy_BSE_DDMMYYYY.csv`, kept for replay/audit and the historical backfill. | Written by `ingestion/nse_client.py` and `ingestion/bse_client.py`; read by `pipeline/data_audit.py` and the backfill path. |
+| `fo_bhavcopy/` | Daily NSE F&O bhavcopy: one row per contract with OHLC, open interest and its change, volume and settlement, 2019 onwards. | `fetch_fo_bhavcopy.py`; parsed into `market_state_b.fno_oi_daily` (task docs: 1,930 days, 16.2M rows — unverified here). |
+| `index_constituents/` | Current index-member CSVs from niftyindices.com: exactly three `*_current.csv` files (Nifty 50, Nifty 100, Midcap 150) on 30 Oct. Current members only, no history, so a backtest on it has survivorship bias. | `load_index_membership.py`. |
+| `index_history/` | Dated Nifty constituent-change notices (PDFs, ~444 equity notices from 2019) plus current-member anchor CSVs, used to rebuild valid_from/valid_to intervals. | `fetch_index_history.py`. |
+| `price_bands/` | One NSE `sec_list_DDMMYYYY.csv` per session: symbol/series, circuit band (2/5/10/20/40% or No Band) and GSM remarks; the band-hit itself is derived later from OHLC. | `fetch_price_bands.py`; loaded into `price_bands`. |
+| `raw_market/nsdl_fpi_daily/`, `raw_market/nsdl_fpi_fortnight/` | Daily FPI flows by route, and fortnightly sector-wise FPI holdings (AUC) plus net flows as static HTML per fortnight. Sibling sets: `nsdl_reports/` (AUC country/category, ODI/P-note totals) and `nsdl_limits/` (per-company foreign-investment limits, current snapshot only). | `fetch_nsdl_raw.py`; only `nsdl_fpi_daily` is a daily `jobs.yaml` job. |
+| `tax_sources/` | Enacted Finance Act / Gazette PDFs. Every `tax_rule` row carries the source URL, page and a verbatim quote; missing years are listed by `--check`. | `build_tax_rules.py`. |
+| `input_cost_series/`, `commodity_series/` | Commodity prices, WPI item series, IMD rainfall and news price points behind the factor spine/input-cost work (CSV/JSON, dated). | `fetch_commodity_series.py`, `fetch_wpi_items.py`, `fetch_imd_rainfall.py`, `extract_news_prices.py`. |
+| `user_research/`, `user_research_drive/` | Drive research material — broker reports, user spreadsheets/docs, videos, downloaded zips and the extracted tree. No registry points at it; the 27 Oct census counted 3,181 local + 237 Drive files while the 30 Oct v4 design counted 529 Drive files, so the count is unverified here. | Manual/rclone; `tasks/archive/optimizations/HANDOFF_2026-10-26.md` records the extraction. |
+| `decks_full/` | Investor-presentation PDFs, content-addressed as `<sha[:2]>/<sha>.pdf`; BSE filings plus NSE-only decks. 23,321 files / 116 GB on 27 Oct. | `fetch_decks.py`; `load_deck_chunks.py`; raw NSE announcement JSON in `raw_market/nse_announcements/`. |
+| `results_pdfs/` | Quarterly-results PDFs, `<quarter_end>/<sha256>.pdf`. 6,279 on D and 14,169 on Drive on 27 Oct (16,680 of 17,007 registry rows, 98.1%, including Drive). | `results_notes.py`; Drive copy at `gdrive:InfoDiffusion_archive/results_pdfs`. |
+| `concall_pdfs/` | Concall transcript PDFs, content-addressed as `<sha[:2]>/<sha256>.pdf`, with `_manifest.jsonl` (corporate_documents id, ISIN, sha, known_at). The sibling `concall_pdfs_probe/` holds 773 probe downloads (27 Oct). | `concall_refetch.py`. |
+| `material_announcement/` | Material-announcement PDFs under `<kind>/<symbol>/<key>.pdf`, downloaded from the original URL by the same generic downloader as decks/ARs/RBI. The 27 Oct census found only 2 of 15,250 window filings held, so this is mostly a fetch target, not a populated store. | `fetch_originals.py`. |
+| `nse_announcements/` | Raw NSE corporate-announcement JSONL per run and symbol (subject, description, exchange dissemination time, attachment URL, bucket), plus downloaded attachments. Used to find NSE-only decks and transcripts. | `nse_announcements.py`; `fetch_decks.py` reads `raw_market/nse_announcements/`. |
+| `raw_market/amfi_nav/` | AMFI NAV history, one gzipped file per calendar month (`YYYY-MM.txt.gz`, all schemes); NAV of day d is known at the end of d, never before. | `fetch_etf_nav.py`; builds `fund_nav`, `etf_premium`, `etf_inav`. |
+| `ar_queue/` | Annual-report ingestion queue and state: vocabulary, placeholder-ISIN map, wrong-company scan outputs and temporary text. | `ar_queue.py`, `ingest_annual_reports.py`. |
+| `macro_pdfs/` | RBI, Union and state budget, and Economic Survey PDFs. The 27 Oct census found 493 files on Drive and 373 registered. | `ingestion/macro_pdf_fetcher.py`; `MACRO_PDFS_DIR`. |
+| `pilot60_history/` | BSE 2019-01-01..2024-03-31 document history for the pilot-60: `<symbol>/<bucket>/<newsid>.pdf` with a CSV and a SQLite manifest. | `fetch_pilot60_history.py`. |
+| `nse_shp_xbrl_pilot/` | Raw shareholding XBRL for the pilot: 563 gzipped filings downloaded from 566 indexed (3 fetch 404s), parsed into `shp_xbrl_pilot.db` and copied into the core v4 store. | `fetch_shp_xbrl_pilot.py`; `tasks/arch_v4/SHP_XBRL_PILOT_REPORT_2026-10-31.md`, `tasks/STATE.md`. |
+| `reddit/` | Reddit question-mining dumps used to build the question bank. | `fetch_reddit_questions.py`. |
+| `D:\RealityEngine\pdfs` (outside `raw/`) | Legacy annual-report PDF pile, 5,364 files on 27 Oct, reused rather than duplicated under `raw/pdfs`. | `PDFS_DIR` in `reality_engine/config.py`; `ingest_annual_reports.py`. |
```

## 2026-11-01T17:48:08+05:30 | kakazuya (Wolf) | f17ca132 Workspace clean-up: machines folder, OCR findings, doc gate, pilot bank, workspace fix plan
```diff
-> **DOCUMENTATION RULE (Shivam, 2026-10-31, strict).** Any work that is touched goes into the documentation in the same change, for Claude and for dsh workers on both laptops. `tasks/STATE.md` is the one live state: short, current, overwritten in place. Update every doc that states what changed, and remove or archive stale copies to `tasks/archive/`: an old copy beside a new one is a defect. Check any number taken from a doc against the repo or stores. `.git/hooks/pre-commit` (`reality_engine/scripts/doc_gate.py`) refuses a merge on `main` without `tasks/STATE.md`, and a code commit on `main` without a doc.
+> **DOCUMENTATION RULE (Shivam, 2026-10-31, strict).** Any work that is touched goes into the documentation in the same change, for Claude and for dsh workers on both laptops. `tasks/STATE.md` is the one live state: short, current, overwritten in place. Update every doc that states what changed, and remove or archive stale copies to `tasks/archive/`: an old copy beside a new one is a defect. Check any number taken from a doc against the repo or stores. `.git/hooks/pre-commit` (`reality_engine/scripts/doc_gate.py`) refuses a merge on `main` without `tasks/STATE.md`, and any commit on `main` whose code files are not named in a doc changed by that same commit (on a merge, `tasks/STATE.md` alone does not count).
+>
+> **NO DOCS, NO MERGE (Shivam, 2026-11-01).** Code without its documentation is harmful: it loses ground without anyone knowing. A worker's branch is not merged until the docs for what it changed are updated; after every merge Claude reads the diff and confirms the docs say what the code now does. **When Shivam asks to close a session, or says he is about to:** run `python reality_engine/scripts/doc_gate.py --sweep` and `python -m reality_engine.scripts.data_inventory`, fix everything they list, check each doc in the workspace against the work done, and merge or report every finished worktree before closing. This binds Wolf, Eagle and every worker.
+> **SCOPE RULE (Shivam, 2026-11-01).** This is a searchable store where every question becomes a query, and it computes what filings do not state. A number absent from the documents is a calculation to define, not a gap: extract the inputs, compute it, show the inputs. "No rows" in a store means not extracted yet. Before calling anything absent, check `tasks/DATA_INVENTORY.md` (generated daily from the disk, never hand-edited) and search the raw text; NOT IN DATA needs both.
```

## 2026-11-01T17:55:04+05:30 | kakazuya (Wolf) | 3bed50bf Short start files: AGENTS.md 57 lines, STATE.md 27 lines; search and read fences
```diff
-> No full chunking, tagging, embedding or loading of any dataset before step 5 passes. Every decision and every deviation is appended, dated, to `D:\RealityEngine\plans\DECISION_LOG.md` (also on `gdrive:InfoDiffusion_archive/plans`). Read it at the start of every session. Details are in `tasks/NEXT_SESSIONS_PLAN_2026-10-27.md` and `tasks/QUERY_TEMPLATES_2026-10-27.md`.
+> No full chunking, tagging, embedding or loading of any dataset before step 5 passes. Every decision and every deviation is appended, dated, to `D:\RealityEngine\plans\DECISION_LOG.md` (also on `gdrive:InfoDiffusion_archive/plans`). At session start, read its last 5 entries only. Details are in `tasks/NEXT_SESSIONS_PLAN_2026-10-27.md` and `tasks/QUERY_TEMPLATES_2026-10-27.md`.
-Reality Engine — Fundamental Reality Engine is a **dense-substrate, all-peers ensemble** Indian-equity intelligence platform with **continuous self-correction**. It ingests a lot of data (price, financials, concalls/PPT/Vahan/MF/RBI/Budget/PIB/YouTube) but does NOT reason over raw inside the limited LLM context window — raw is kept only as audit trail / replay source. Every signal is **quantized into a dense feature substrate**, then reasoned over by a competing ensemble of peer lenses (FF5 is one peer among many, not the trunk). Decisions are revisable continuously: the market-closed window is used to densely process/reason whatever data exists, even if incomplete — that is the stock-prediction ballgame. Multimodal ingestion (Budget/RBI/Concall audio/YouTube via yt-dlp+Whisper) and hybrid dense + FTS5 search (NumPy vector indexes) feed the substrate, not the decision context directly.
+## Start here, and read nothing else first
+1. `tasks/STATE.md`: current step, exact next action, running jobs, blockers.
+2. The brief or the one plan it names.
+3. Only the files that brief names. Find code with code-intel (`definition`, `symbols`, `module_map`) and data with reality-data (`catalog`, `schema`). Do not survey the repo, and do not read `tasks/archive/`, `.tmp/` or job folders unless the task names them.
+Finish one step per session. Commit it and write the next action into `tasks/STATE.md`. Hand off by about 150k tokens. Scripts print summaries; details go in files.
-## 1. System Architecture & Directory Map
+Reference, only when needed: `docs/DEVELOPER_GUIDE.md`, `docs/RAW_DATA_FAMILIES.md`, `machines/README.md`, `tasks/DATA_INVENTORY.md`.
-```
-btask01/
-├── reality_engine/
-│   ├── db/                 # SQLite (WAL) live databases + FTS5, repository (no PostgreSQL is installed or used)
-│   │   ├── schema.sql      # SQLite DDL (live): business_model_profiles, moat_evaluations, geographic_exposure, regulatory_political_risks, raw_documents, document_chunks, macro_events, ripple_effects (self-ref DAG)
-│   │   ├── postgres_schema.sql # UNUSED: Postgres DDL kept for reference only; nothing runs on it (countries, industries, companies, business_model_profiles, moat_evaluations, raw_documents, document_chunks ivfflat, macro_events, ripple_effects PN/MN/S, financial_metrics, model_explainer_rankings, lens_activation_log, pruning_decay_config)
-│   │   ├── delivered_filings.py  # DELIVERED (normalized) filings/price/financial facts vs raw_documents (audit/replay) separation — raw is never the decision context
-│   │   └── repository.py   # Query API & atomic persistence (moat_score GENERATED, ENI, ripple CTE, model rankings, dense substrate promotion)
-│   ├── ingestion/          # Multimodal feeds with yt-dlp+Whisper & layout PDF parsing
-│   │   ├── master_sync.py  # NSE & BSE scrip list synchronizer (ISIN anchor)
-│   │   ├── nse_client.py   # NSE Full Bhavcopy, deliverable volume, PIT insider trades
-│   │   ├── bse_client.py   # BSE Bhavcopy, corporate filings, announcements
-│   │   ├── fundamentals_client.py # Quarterly/annual financials & balance sheet metrics → peer_financial_metrics
-│   │   ├── financially_free_client.py # Advance/decline & market breadth aggregator
-│   │   ├── headless_fetcher.py # Headless (no-browser) fetch of Vahan/MF/RBI/PIB/Budget aux feeds → raw_documents (no GPU needed)
-│   │   ├── telegram_client.py # Thread listener with mock/offline fallback mode
-│   │   ├── youtube_transcriber.py # yt-dlp + Whisper (local) + RapidOCR DirectML diarization (budget/RBI/Concall MP4) — RX 6700 XT, no cloud
-│   │   └── pdf_ingestor.py      # Layout-aware PyMuPDF/Marker for Budget/Economic Survey
-│   ├── processing/         # Analytics, distillation, ensemble, self-correction & causal reasoning
-│   │   ├── technical_engine.py    # Rolling SMAs, RSI(14), delivery spike ratios (cutoff excludes plain noise)
-│   │   ├── fundamental_engine.py  # YoY/QoQ revenue & PAT acceleration scores → financial_metrics
-│   │   ├── financial_validator.py # Financial figure sanity/validation before dense-substrate promotion
-│   │   ├── business_profiler.py   # Builds business_model_profiles archetype/recurrence/pricing_power
-│   │   ├── composite_screener.py  # All-peers weighted ensemble ranker (FF5 + quality/policy/supply lenses), NOT top-down-only
-│   │   ├── moat_scorer.py         # Moat=0.25*SC+0.25*NE+0.20*CA+0.20*IA+0.10*ES, width/trajectory
-│   │   ├── policy_engine.py       # ENI=Severity(±5)×Prob, regulatory_political_risks aggregator
-│   │   ├── distillation_engine.py # EAV + JSON business cyclicality & supply chain parameters → DENSE SUBSTRATE
-│   │   ├── distillation_pruner.py # Raw→dense promotion + decayed-signal pruning helper
-│   │   ├── vision_engine.py       # Multimodal vision-language extraction (slides/charts/tours) → visual_evidence_artifacts
-│   │   ├── causal_engine.py       # Recursive CTE ripple_chain: PN=∏Pi, MN=RawN×PN×β, S=|MN|×20/(1+ln(1+Lag))
-│   │   ├── macro_simulator.py     # Macro policy shock propagation & impact matrix
-│   │   ├── pruning_engine.py      # Raw→dense promotion, decay λ; OWNS prune_decayed_signals(); structural-milestone (is_structural_milestone=1, T½ INF) survival
-│   │   ├── ocr_engine.py          # RapidOCR / DirectML image & document text extractor
-│   │   ├── document_parser.py     # PDF & presentation parser with section chunking → document_chunks (SQLite) + FTS5
-│   │   ├── event_graph.py         # (planned — Task 15/16) Transient event-graph spawner: parse %/date/exceptions, 2nd-order fwd/back supply chain
-│   │   ├── ensemble_ranker.py     # (planned — Task 15/16) Per-stock/sector/geo/time+conditions + investor-majority model_explainer_rankings
-│   │   ├── eod_corrector.py       # (planned — Task 15/16) Continuous self-correction: EOD price+FII/DII+event batch, per-scrip learned noise floor
-│   │   ├── substrate_hygiene.py   # Trust layer: quarantines test/demo/synthetic-ISIN rows, reports structural degradation (constant features, template-less policy coverage); owns substrate_quarantine
-│   │   ├── peer_graph.py          # Analog peer graph: precomputed nearest neighbours over quantified substrate with feature-signal gating, per-pair coverage, drivers and anchor baselines; owns company_peer_graph/company_peer_features/company_peer_runs
-│   │   └── structural_theories.py # (planned — Task 15/16) Abstraction for permanent priors (profit-jump spotting, cheap-value traps); concept already defined in pruning_decay_config.is_structural_milestone, not a separate module yet
-│   ├── pipeline/           # End-to-end operational pipelines
-│   │   ├── phase1_runner.py       # Ingestion, distillation to dense substrate, and checkpoint audit runner
-│   │   ├── backfill.py            # Historical Bhavcopy session backfiller
-│   │   ├── panic_monitor.py       # Market drawdown & crisis bargain absorption scanner
-│   │   └── inbox_runner.py        # Local inbox PDF/image scanning & indexing → raw_documents
-│   ├── search/             # Hybrid lexical & vector retrieval
-│   │   └── hybrid_search.py       # legacy search (LanceDB/bge + FTS5); the live search is plugins/reality-data/server/search_docs.py
-│   ├── agent/              # High-context AI agent orchestration & deterministic tools
-│   │   ├── schemas.py             # Generalized Pydantic lens contracts (MacroEventExtraction, AdjacentPossibleExtraction, VideoIntelligenceExtraction, any lens)
-│   │   ├── tools.py               # Deterministic quantitative & causal tools (moat, ENI, ripple CTE, ensemble rank, event-graph)
-│   │   └── orchestrator.py        # Multi-lens thesis synthesizer (dense substrate → peer ensemble → transient graph → MoE ranking → correction loop)
-│   ├── reporting/          # Multi-format output exporters
-│   │   └── writer.py              # JSON, Markdown, and HTML report generator
-│   ├── ui/                 # Interactive financial terminal
-│   │   └── dashboard.py           # Streamlit 6-tab analytical web application
-│   ├── tests/              # Comprehensive test suite
-│   ├── cli.py              # Unified CLI entry point
-│   └── config.py           # Paths, PRAGMAs, API headers, and thresholds
-├── .kilo/
-│   ├── command/            # Project slash commands (/test, /bootstrap, /dashboard, etc.)
-│   ├── agent/              # Specialized agents (quant-analyst, macro-graph, pipeline-tester)
-│   ├── setup-script.ps1    # Agent Manager worktree setup (PowerShell)
-│   ├── setup-script.sh     # Agent Manager worktree setup (POSIX)
-│   ├── run-script.ps1      # Agent Manager run/dashboard trigger (PowerShell)
-│   ├── run-script.sh       # Agent Manager run/dashboard trigger (POSIX)
-│   └── kilo.jsonc          # Project configuration & schema
-```
-## 2. Core Workflows & Operational Commands
-### A. Testing & Verification
-Execute the test suite to verify ingestion, distillation, ensemble screening, causal reasoning, self-correction, agent synthesis, and UI contracts:
-```bash
-# Run all unit tests
-python -m unittest discover -s reality_engine/tests -p "test_*.py"
-# Run a specific test module
-python -m unittest reality_engine.tests.test_phase1
-python -m unittest reality_engine.tests.test_quant_hardening
-python -m unittest reality_engine.tests.test_agent_and_reporting
-python -m unittest reality_engine.tests.test_cli_and_dashboard
-python -m unittest reality_engine.tests.test_derived_substrate
-python -m unittest reality_engine.tests.test_peer_graph_and_hygiene
-```
-### B. Bootstrap & Data Ingestion
-Initialize the database, ontologies, and historical market data:
-```bash
-# 1. Seed dynamic parameter ontologies and canonical causal graph nodes
-python reality_engine/cli.py seed-ontologies
-# 2. Synchronize master company directory across NSE and BSE
-python reality_engine/cli.py sync-master
-# 3. Backfill 25 historical Bhavcopy sessions
-python reality_engine/cli.py backfill --days 25
-# 4. Run full Phase 1 pipeline (Ingestion + Distillation to dense substrate + Top 200 checkpoint)
-python reality_engine/cli.py run-phase1 --days 25 --top 200 --workers 8
-# 5. Audit Top 200 data completeness checkpoint (DELIVERED facts + dense substrate)
-python reality_engine/cli.py verify-checkpoint
-```
-### C. Visual Dashboard Workflow
-Launch the interactive Streamlit dashboard:
-```bash
-python reality_engine/cli.py dashboard --port 8501 --host localhost
-# Web interface available at http://localhost:8501
-```
-### D. All-Peers Ensemble Screening & Alpha Generation
-```bash
-# Screen top 20 candidates via ALL-PEERS weighted ensemble (FF5 + quality/policy/supply lenses)
-python reality_engine/cli.py screen --universe nifty200 --top 20 --ensemble
-# Scan for panic/crisis bargain candidates (drawdown absorption)
-python reality_engine/cli.py screen --crisis
-python reality_engine/cli.py monitor-panic
-# Synthesize daily high-conviction multi-lens thesis and export JSON/MD/HTML reports
-python reality_engine/cli.py run-daily-alpha --universe nifty200 --top 20 --top-theses 5 --ensemble
-# Inspect full intelligence dossier for a single stock (dense substrate + rankings)
-python reality_engine/cli.py inspect-stock HAL
-```
-### E. Transient Event-Graph & Causal Reasoning
-```bash
-# Trace downstream transmission walk from a macro/policy node
-python reality_engine/cli.py trace-causal-chain --node UNION_BUDGET_2026_RAIL_CAPEX --max-hops 3
-# Simulate shock propagation across sectors and companies
-python reality_engine/cli.py simulate-macro-shock --shock COMMODITY_CRUDE_OIL --sector ALL
-# Spawn a transient event-graph (e.g. US tariff removal): parse %/date/exceptions, 2nd-order fwd/back supply chain
-python reality_engine/cli.py spawn-event-graph --event US_TARIFF_TEXTILE_RELIEF --max-hops 3
-# Inspect per-stock/sector/geo + investor-majority model rankings
-python reality_engine/cli.py rank-models --symbol HAL --investor-majority FII
-```
-### F. Continuous Self-Correction (EOD + Event)
-```bash
-# EOD correction batch: EOD price + FII/DII + major event → re-rank lenses, mutate embeddings, update substrate
-python reality_engine/cli.py correct-eod --universe nifty200
-# Event-driven correction (material news only, NOT intraday noise)
-python reality_engine/cli.py correct-event --event US_TARIFF_TEXTILE_RELIEF
-# Show learned per-scrip noise floors
-python reality_engine/cli.py noise-floor --symbol TITAGARH
-```
-### G. Inbox Ingestion & Concall Search
-```bash
-# Process research reports and charts from reality_engine/data/inbox/
-python reality_engine/cli.py process-inbox
-# Headless fetch of auxiliary feeds (Vahan/MF/RBI/PIB) without a browser
-python reality_engine/cli.py fetch-headless --feeds vahan,mf,rbi,pib
-# Search concall transcripts and investor presentations (hybrid lexical + vector)
-python reality_engine/cli.py search-concall --query "order book capex margin guidance" --symbol TITAGARH
-```
-### H. Substrate Trust & Analog Peers
-```bash
-# Materialize the quarantine key set and print the degradation report
-# (test fixtures, demo seeds, synthetic-ISIN companies; constant features, etc.)
-python -m reality_engine.scripts.run_substrate_hygiene
-# Precompute analog nearest neighbours over the dense substrate (structural families)
-python -m reality_engine.scripts.run_peer_graph --top-k 20
-python -m reality_engine.scripts.run_peer_graph --dry-run    # gate report only, no writes
-```
-Both scripts print an `ALL CHECKS PASSED` block and are idempotent. Read peers back with
-`peer_graph.neighbours(conn, "TITAGARH")` — every row carries similarity, coverage, shared
-families, the anchor's baseline (so `lift` is interpretable) and the features that drove the match.
+A new rule here needs a repeat failure and a check that enforces it. Once a check enforces a rule, shorten its text here.
-## 4. Raw Data Families on `D:\RealityEngine\raw`
-`reality_engine/config.py` sets `RAW_ROOT` from `REALITY_RAW_ROOT` (default `D:\RealityEngine\raw`) and `raw_dir(source)` creates one folder per family. Raw files are the audit/replay copy (rule 4), and `reality_engine/raw_store.py` content-addresses identical bytes. `plugins/dsh-worker/jobs.yaml` schedules the daily fetchers. **This HP worker has no `D:` copy**, so the file counts and volumes below are the dated 27-31 Oct task-record measurements, not re-counted here; they are marked where they matter. Before this section AGENTS.md named none of these families; only task docs and `tasks/STATE.md` named a few.
-| Family | What it holds | Written / read by |
-|---|---|---|
-| `raw_market/` | Exchange API and bhavcopy dumps, one file per day/month/window: NSE CM/full bhavcopy + delivery, BSE bhavcopy + deliverables, index closes, participant OI/volume, FII derivative stats, SME, PIT/SAST/corporate-action/bulk-block-short/results-XBRL JSON and CSV, plus `masters/`, board meetings, `mc_fiidii/`. | `fetch_market_raw.py`, `fetch_nse_api_raw.py`, `load_market_raw.py`; daily jobs in `jobs.yaml`. |
-| `bhavcopy/` | Legacy NSE/BSE bhavcopy backups (`BHAVCOPY_DIR`): `sec_bhavdata_full_DDMMYYYY.csv`, `ind_close_all_DDMMYYYY.csv`, `BhavCopy_BSE_DDMMYYYY.csv`, kept for replay/audit and the historical backfill. | Written by `ingestion/nse_client.py` and `ingestion/bse_client.py`; read by `pipeline/data_audit.py` and the backfill path. |
-| `fo_bhavcopy/` | Daily NSE F&O bhavcopy: one row per contract with OHLC, open interest and its change, volume and settlement, 2019 onwards. | `fetch_fo_bhavcopy.py`; parsed into `market_state_b.fno_oi_daily` (task docs: 1,930 days, 16.2M rows — unverified here). |
-| `index_constituents/` | Current index-member CSVs from niftyindices.com: exactly three `*_current.csv` files (Nifty 50, Nifty 100, Midcap 150) on 30 Oct. Current members only, no history, so a backtest on it has survivorship bias. | `load_index_membership.py`. |
-| `index_history/` | Dated Nifty constituent-change notices (PDFs, ~444 equity notices from 2019) plus current-member anchor CSVs, used to rebuild valid_from/valid_to intervals. | `fetch_index_history.py`. |
-| `price_bands/` | One NSE `sec_list_DDMMYYYY.csv` per session: symbol/series, circuit band (2/5/10/20/40% or No Band) and GSM remarks; the band-hit itself is derived later from OHLC. | `fetch_price_bands.py`; loaded into `price_bands`. |
-| `raw_market/nsdl_fpi_daily/`, `raw_market/nsdl_fpi_fortnight/` | Daily FPI flows by route, and fortnightly sector-wise FPI holdings (AUC) plus net flows as static HTML per fortnight. Sibling sets: `nsdl_reports/` (AUC country/category, ODI/P-note totals) and `nsdl_limits/` (per-company foreign-investment limits, current snapshot only). | `fetch_nsdl_raw.py`; only `nsdl_fpi_daily` is a daily `jobs.yaml` job. |
-| `tax_sources/` | Enacted Finance Act / Gazette PDFs. Every `tax_rule` row carries the source URL, page and a verbatim quote; missing years are listed by `--check`. | `build_tax_rules.py`. |
-| `input_cost_series/`, `commodity_series/` | Commodity prices, WPI item series, IMD rainfall and news price points behind the factor spine/input-cost work (CSV/JSON, dated). | `fetch_commodity_series.py`, `fetch_wpi_items.py`, `fetch_imd_rainfall.py`, `extract_news_prices.py`. |
-| `user_research/`, `user_research_drive/` | Drive research material — broker reports, user spreadsheets/docs, videos, downloaded zips and the extracted tree. No registry points at it; the 27 Oct census counted 3,181 local + 237 Drive files while the 30 Oct v4 design counted 529 Drive files, so the count is unverified here. | Manual/rclone; `tasks/archive/optimizations/HANDOFF_2026-10-26.md` records the extraction. |
-| `decks_full/` | Investor-presentation PDFs, content-addressed as `<sha[:2]>/<sha>.pdf`; BSE filings plus NSE-only decks. 23,321 files / 116 GB on 27 Oct. | `fetch_decks.py`; `load_deck_chunks.py`; raw NSE announcement JSON in `raw_market/nse_announcements/`. |
-| `results_pdfs/` | Quarterly-results PDFs, `<quarter_end>/<sha256>.pdf`. 6,279 on D and 14,169 on Drive on 27 Oct (16,680 of 17,007 registry rows, 98.1%, including Drive). | `results_notes.py`; Drive copy at `gdrive:InfoDiffusion_archive/results_pdfs`. |
-| `concall_pdfs/` | Concall transcript PDFs, content-addressed as `<sha[:2]>/<sha256>.pdf`, with `_manifest.jsonl` (corporate_documents id, ISIN, sha, known_at). The sibling `concall_pdfs_probe/` holds 773 probe downloads (27 Oct). | `concall_refetch.py`. |
-| `material_announcement/` | Material-announcement PDFs under `<kind>/<symbol>/<key>.pdf`, downloaded from the original URL by the same generic downloader as decks/ARs/RBI. The 27 Oct census found only 2 of 15,250 window filings held, so this is mostly a fetch target, not a populated store. | `fetch_originals.py`. |
-| `nse_announcements/` | Raw NSE corporate-announcement JSONL per run and symbol (subject, description, exchange dissemination time, attachment URL, bucket), plus downloaded attachments. Used to find NSE-only decks and transcripts. | `nse_announcements.py`; `fetch_decks.py` reads `raw_market/nse_announcements/`. |
-| `raw_market/amfi_nav/` | AMFI NAV history, one gzipped file per calendar month (`YYYY-MM.txt.gz`, all schemes); NAV of day d is known at the end of d, never before. | `fetch_etf_nav.py`; builds `fund_nav`, `etf_premium`, `etf_inav`. |
-| `ar_queue/` | Annual-report ingestion queue and state: vocabulary, placeholder-ISIN map, wrong-company scan outputs and temporary text. | `ar_queue.py`, `ingest_annual_reports.py`. |
-| `macro_pdfs/` | RBI, Union and state budget, and Economic Survey PDFs. The 27 Oct census found 493 files on Drive and 373 registered. | `ingestion/macro_pdf_fetcher.py`; `MACRO_PDFS_DIR`. |
-| `pilot60_history/` | BSE 2019-01-01..2024-03-31 document history for the pilot-60: `<symbol>/<bucket>/<newsid>.pdf` with a CSV and a SQLite manifest. | `fetch_pilot60_history.py`. |
-| `nse_shp_xbrl_pilot/` | Raw shareholding XBRL for the pilot: 563 gzipped filings downloaded from 566 indexed (3 fetch 404s), parsed into `shp_xbrl_pilot.db` and copied into the core v4 store. | `fetch_shp_xbrl_pilot.py`; `tasks/arch_v4/SHP_XBRL_PILOT_REPORT_2026-10-31.md`, `tasks/STATE.md`. |
-| `reddit/` | Reddit question-mining dumps used to build the question bank. | `fetch_reddit_questions.py`. |
-| `D:\RealityEngine\pdfs` (outside `raw/`) | Legacy annual-report PDF pile, 5,364 files on 27 Oct, reused rather than duplicated under `raw/pdfs`. | `PDFS_DIR` in `reality_engine/config.py`; `ingest_annual_reports.py`. |
```

## 2026-11-01T18:32:46+05:30 | kakazuya (Wolf) | 0635b046 Carry Shivam's rulings into every session: RULINGS.md and a session start hook
```diff
-1. `tasks/STATE.md`: current step, exact next action, running jobs, blockers.
+1. `tasks/RULINGS.md` and `tasks/STATE.md`: Shivam's rulings, current step, exact next action, running jobs, blockers. A session start hook (`reality_engine/scripts/load_context.py`) loads both, also after compaction.
```

## 2026-11-01T23:42:49+05:30 | kakazuya (Wolf) | 0b62ba5f Record 1 Nov rulings: 450k sessions, private folder moved out, model list
```diff
-Finish one step per session. Commit it and write the next action into `tasks/STATE.md`. Hand off by about 150k tokens. Scripts print summaries; details go in files.
+Finish one step per session. Commit it and write the next action into `tasks/STATE.md`. Write the wrap-up at 400k tokens; the session limit is 450k. Scripts print summaries; details go in files.
```

## 2026-11-02T00:12:30+05:30 | kakazuya (Wolf) | 7c8e3ffe Goal: Build a small ticket tracker that every session sees cheaply and that commits and worker start
```diff
+Open tickets are in `tasks/TASKS.md`; the session card is `python -m reality_engine.scripts.task_board card` and the rows `python -m reality_engine.scripts.task_board list`. A commit on `main` names its ticket (`T-<digits>`) or says `No-ticket: <reason>`, a worker start needs `Ticket:` or `No-ticket:`, and `done` runs the row's accept command.
```

## 2026-11-02T04:22:35+05:30 | kakazuya (Wolf) | 0bf94539 T-045 core docs read line by line: AGENTS, RULINGS, guide, raw families, machines
```diff
-> **Read `tasks/FRAMEWORK.md` first.** It is the authority file (set by Shivam, 2026-10-08) and overrides this guide wherever they disagree: cash-only long book, risk limits, benchmark, proof rules, and the order of work. Live status and next steps are in `tasks/STATE.md`. Moat / ENI / ripple seeds are set aside until a tested strategy beats them. Note: rule 1 below ("ISINs remain immutable") is wrong in practice. ISINs change on splits and face-value changes, so price history needs an ISIN-history map.
+> **`tasks/FRAMEWORK.md` is the authority file** (set by Shivam, 2026-10-08) and overrides this guide wherever they disagree: cash-only long book, risk limits, benchmark, proof rules, and the order of work. Read it when a task touches those. Moat / ENI / ripple seeds are set aside until a tested strategy beats them.
-## 3. Key Design Rules & Conventions
+## Key design rules and conventions
-1. **Permanent ISIN Anchor**: All equity records, price history, and fundamentals must link to `master_companies.isin`. Tickers change, demerge, or rename; ISINs remain immutable.
-2. **Storage (live, 2026-10-24)**: everything runs on local files, no database server. SQLite in WAL mode holds the live data: `equity_intelligence.db` (main: companies, prices, filings, flows, policy, substrate, `document_chunks` + FTS5), `ar_facts.db`, `deck_figures.db`, `concall_facts.db`, `results_xbrl.db`, `bse_announcements.db` (all in `reality_engine/data/`). A dated read-only DuckDB snapshot (`data/snapshots/truth_<date>.duckdb`) holds adjusted prices and point-in-time research tables for backtests and scans. Embeddings are NumPy index folders, one model per folder (`vector_index_nemotron8b` = Nemotron-3-Embed-8B, 4096-d, transcripts/decks/announcements/macro; `vector_index_qwen8b_ar` = Qwen3-8B annual reports, partial; `vector_index` = old bge-small). PostgreSQL/pgvector was the original design but was never installed; `postgres_schema.sql` is reference only, and pgvector could not index 4096-d vectors anyway. Read data through the `reality-data` MCP tools. **Delivered (normalized) facts** live in `business_model_profiles` / `financial_metrics` / `model_explainer_rankings`; **raw_documents** are audit/replay only. Agents query `equity_intelligence.db` and the other SQLite stores through `reality_engine.db.readonly.connect_ro` (or the `reality-data` tools), never a bare `sqlite3.connect`; keep statements bounded and never run correlated subqueries or unindexed `GROUP BY` over `document_chunks`. Subagents have no wall-clock cap in dsh 0.2.1: a parent must `interrupt_agent` a child that has run over 15 minutes (steering cannot reach a child stuck inside a tool call).
+1. **Permanent ISIN Anchor**: All equity records, price history, and fundamentals must link to `master_companies.isin`. Tickers change, demerge, or rename, and ISINs themselves change on splits and face-value changes, so follow them through `symbol_isin_history` (changes applied: `isin_rekey_log`).
+2. **Storage (live, 2026-10-24)**: everything runs on local files, no database server. SQLite in WAL mode holds the live data: `equity_intelligence.db` (main: companies, prices, filings, flows, policy, substrate, `document_chunks` + FTS5), `ar_facts.db`, `deck_figures.db`, `concall_facts.db`, `results_xbrl.db`, `results_notes.db`, `bse_announcements.db`, `chunks_v2.db` (all in `reality_engine/data/`). A dated read-only DuckDB snapshot (`data/snapshots/truth_<date>.duckdb`) holds adjusted prices and point-in-time research tables for backtests and scans. Embeddings are NumPy index folders, one model per folder (`vector_index_nemotron8b` = Nemotron-3-Embed-8B, 4096-d, transcripts/decks/announcements/macro; `vector_index_qwen8b_ar` = Qwen3-8B annual reports, partial; `vector_index_qwen8b` = Qwen3-8B; `vector_index` = old bge-small). PostgreSQL/pgvector was the original design but was never installed; `postgres_schema.sql` is reference only, and pgvector could not index 4096-d vectors anyway. Read data through the `reality-data` MCP tools. **Delivered (normalized) facts** live in `business_model_profiles` / `financial_metrics` / `model_explainer_rankings`; **raw_documents** are audit/replay only. Agents query `equity_intelligence.db` and the other SQLite stores through `reality_engine.db.readonly.connect_ro` (or the `reality-data` tools), never a bare `sqlite3.connect`; keep statements bounded and never run correlated subqueries or unindexed `GROUP BY` over `document_chunks`. Subagents have no wall-clock cap in dsh 0.2.1: a parent must `interrupt_agent` a child that has run over 15 minutes (steering cannot reach a child stuck inside a tool call).
-   - OCR: RapidOCR DirectML → PyMuPDF text extraction when GPU absent.
-   - Market breadth: external web → local NSE Bhavcopy aggregation.
-   - Aux feeds: headline browser scrape → `headless_fetcher.py` no-browser fetch when GUI blocked.
+   - OCR (`processing/ocr_engine.py`): RapidOCR on DirectML or CUDA, else CPU, which is the faster choice on the MSI's GTX 1050 Ti. Pilot page OCR runs on the HP with TextRecognizer: `machines/HP_LAPTOP.md`.
+   - Market breadth: `financially_free_client.py` browser session → local SQLite and NSE index breadth.
+   - Blocked exchange endpoints: `headless_fetcher.py` takes cookies or a JWT from a headless browser and replays them over HTTP; it fails closed without Playwright.
-10. **Deterministic Agent Tools (Generalized Pydantic Lenses)**: Agent must call typed Pydantic tools for ANY lens — `MacroEventExtraction{PrimaryConsequence{second_order_effects:[RippleConsequence]}}`, `AdjacentPossibleExtraction{...}`, `VideoIntelligenceExtraction{...}` — never free-text graph/lens creation. `reality_engine/agent/schemas.py` is the contract source; `repository.py` persists transactionally.
+10. **Deterministic Agent Tools (Generalized Pydantic Lenses)**: Agent must call typed Pydantic tools for ANY lens — `MacroEventExtraction{PrimaryConsequence{second_order_effects:[RippleConsequence]}}`, `VideoIntelligenceExtraction{...}` — never free-text graph/lens creation. `reality_engine/agent/schemas.py` is the contract source; `reality_engine/db/repository.py` persists transactionally.
```

## 2026-11-04T02:44:12+05:30 | kakazuya (Eagle) | afbe65d1 T-049: docs/PILOT3_BLUEPRINT.md, the persistent record of pilot schema, extraction methods, test met
```diff
-Reference, only when needed: `docs/DEVELOPER_GUIDE.md`, `docs/RAW_DATA_FAMILIES.md`, `machines/README.md`, `tasks/DATA_INVENTORY.md`.
+Reference, only when needed: `docs/PILOT3_BLUEPRINT.md` (pilot schema, methods, results; read before schema or extractor work), `docs/DEVELOPER_GUIDE.md`, `docs/RAW_DATA_FAMILIES.md`, `machines/README.md`, `tasks/DATA_INVENTORY.md`.
```

## 2026-11-04T03:03:49+05:30 | kakazuya (Eagle) | d20a355c No-ticket: docs/DB_BUILD_GUIDELINES.md, the build rules adopted 4 Nov (core document set, structured
```diff
-Reference, only when needed: `docs/PILOT3_BLUEPRINT.md` (pilot schema, methods, results; read before schema or extractor work), `docs/DEVELOPER_GUIDE.md`, `docs/RAW_DATA_FAMILIES.md`, `machines/README.md`, `tasks/DATA_INVENTORY.md`.
+Reference, only when needed: `docs/PILOT3_BLUEPRINT.md` (pilot schema, methods, results; read before schema or extractor work), `docs/DB_BUILD_GUIDELINES.md` (build rules), `docs/DEVELOPER_GUIDE.md`, `docs/RAW_DATA_FAMILIES.md`, `machines/README.md`, `tasks/DATA_INVENTORY.md`.
```

## 2026-11-04T03:49:01+05:30 | kakazuya (Eagle) | 25dd1fe0 Goal: retire the code-intel MCP (an ~800 MB basedpyright language server per worker that saved no ca
```diff
-3. Only the files that brief names. Find code with code-intel (`definition`, `symbols`, `module_map`) and data with reality-data (`catalog`, `schema`). Do not survey the repo, and do not read `tasks/archive/`, `.tmp/` or job folders unless the task names them.
+3. Only the files that brief names. Find code with grep/read, or `code-tools` `outline` for one file's symbols, and data with reality-data (`catalog`, `schema`). Do not survey the repo, and do not read `tasks/archive/`, `.tmp/` or job folders unless the task names them.
```

## 2026-11-09T15:52:32+05:30 | kakazuya (Wolf) | 12bf3e26 T-154: no session-length limit (Shivam 9 Nov; context_guard unregistered, STATE done/pending notes s
```diff
-Finish one step per session. Commit it and write the next action into `tasks/STATE.md`. Write the wrap-up at 400k tokens; the session limit is 450k. Scripts print summaries; details go in files.
+Finish one step per session. Commit it and write the next action into `tasks/STATE.md`. Sessions have no context limit (9 Nov); keep `tasks/STATE.md` notes current with what is done and what is pending. Scripts print summaries; details go in files.
```

## 2026-11-13T15:11:19+05:30 | kakazuya (Eagle) | a689c703 T-206: workspace journal (tasks/JOURNAL.md), ruling, start hook names the latest entry
```diff
-1. `tasks/RULINGS.md` and `tasks/STATE.md`: Shivam's rulings, current step, exact next action, running jobs, blockers. A session start hook (`reality_engine/scripts/load_context.py`) loads both, also after compaction.
+1. `tasks/RULINGS.md` and `tasks/STATE.md`: Shivam's rulings, current step, exact next action, running jobs, blockers. A session start hook (`reality_engine/scripts/load_context.py`) loads both, also after compaction, and names the latest `tasks/JOURNAL.md` entry (learnings: what worked, what failed and why); read that entry next.
```

## 2026-11-21T16:40:24+05:30 | kakazuya (Wolf) | d5670d2c T-233 fast fix loop: golden regression sets + selector-scoped re-runs
```diff
+**Fast fix loop (T-233).** A fix round is scoped, never a full rebuild: `--only selector.json` on `v2.observations`, `research.filing_events` and `research.driver_claims --repair` re-processes just the selected stores/doc_keys/pages into a copy of `--baseline`, and `python -m reality_engine.scripts.regress <pipeline> --db <copy> --baseline <old>` gates it against the hand-graded golden sets in `reality_engine/tests/golden/` (model-free, seconds; exit 1 on any newly broken RIGHT row). Merge only at zero newly broken; read only the changed rows. Details and commands: `docs/FIX_LOOP.md`.
```

## 2026-12-03T20:05:25 | kakazuya | branch main
```diff
+**T3 Code first (Shivam, 3 Dec 2026).** Work runs in T3 Code on Perfect_Machine (the main PC; MSI and Vaibhav's laptop are optional helpers, `machines/PERFECT_MACHINE.md`). Claude, OpenCode and Antigravity (agy) are signed in there: start workers and child sessions with T3's tools (`delegate_task`, threads), not raw PowerShell or CLI calls, wherever T3 can do the job. T3 has no agent memory of its own; this file and `tasks/RULINGS.md` are the shared memory for every agent.
```

## 2026-12-03T20:47:38 | kakazuya | branch main
```diff
+Before any store build, rebuild, recheck or large computation: `docs/SSD_WRITE_PROTOCOL.md` (SSD wear rules, measured).
```
