# Shivam's rulings (rendered from the rules store; max 8,000 chars)
Live rules shown under their first tag (105 live rows in store).

## backtest
- [R-0006] Minimum objective: build at least one promotable strategy whose after-cost, after-tax return beats all 5 benchmark indices (pre-tax) on Prove 2021-2025 and survives locked blind evaluation (2026 once per locked version; fresh holds in R-0010), then recursively improve variants.
- [R-0007] Anchor stock selection on predicted 6m-2y revenue and profit growth; judge a strategy's worst drawdown against the shallower of Nifty Midcap 150 and Nifty Smallcap 250 (not Sensex), while still reporting the Sensex comparison.

## blind_period
- [R-0010] Blind periods 2010-01-01..2015-12-31 and 2027-01-01..2027-06-30 are strictly held back: never train, tune, or compute strategy/factor outcomes over them (training windows 2016-2025 only); allow at most one logged blind look on 2026 (or a held-back period) per locked version after passing 2016-20, 2021-23, and 2024-25.

## colab
- [R-0092] Colab MCP (colab-mcp) is intentionally switched OFF on both machines (since 2026-12-10 22:55 IST): submit all Colab jobs through the Drive job queue (reality_engine/scripts/colab_jobs.py, docs/COLAB.md). Never report colab-mcp or retired harnesses (dsh, agy-worker, gemini-worker) as missing or broken.

## docs
- [R-0050] No docs, no merge: update every affected doc in the same change as code edits, archive stale copies to tasks/archive/, and run doc_gate.py --sweep plus data_inventory before closing a session. [check: doc_gate]
- [R-0051] Keep start-file caps: tasks/STATE.md <= 4,000 chars, tasks/RULINGS.md <= 8,000 chars, AGENTS.md <= 150 lines; stay under caps by moving history out, never by dropping who or what a live rule covers. [check: doc_gate]
- [R-0062] Append a tasks/JOURNAL.md entry (work done, what worked, what failed and why, fixes/carry-forward) when crossing ~400k context and at session wrap-up; every new session reads the latest entry at start.

## fetch
- [R-0013] Never claim data is not held or a quarter is missing until you check tasks/DATA_INVENTORY.md, search raw document text, and inspect QoQ/YoY comparative columns in adjacent quarterly results filings; an empty store table means not extracted yet.
- [R-0016] For small or sparse-disclosure companies (which often lack concalls and decks), read annual reports, quarterly results, credit-rating documents, and material ad hoc announcements (order wins, material gain/loss, audit, management change) first.

## git
- [R-0041] Merge or delete every working branch and worktree within 24 hours.
- [R-0093] Finish one bounded step per session, commit it, and write the exact next action into `tasks/STATE.md`; scripts must print concise summaries to stdout and write row-level details to files. [check: doc_gate]

## machine
- [R-0059] Do not leave main-workstation compute idle: when RAM use < 90% or CPU use < 70%, start queued useful work (disks exempt to protect SSD/HDD wear; helper PC stays capped at <=5 GB RAM); log and report compute waste.
- [R-0070] Until at least 2027-01-10, laptop agavaibh is the main workstation holding the master stores (PC is helper, MSI optional); work only in C:\Users\warri\Downloads\Info_Diffusion_Model (and T3 worktrees bound to its projectId), never in stale OneDrive or C:\Users\agarw\Reality-Engine clones. [check: load_context]

## merge
- [R-0035] Verify every finished worker branch against reviewer-owned locked tests and a hand/sample check, log the review, and only then merge. [check: worker_review, merge_tests]
- [R-0063] Full merge and push authority: merge and push main autonomously without asking Shivam, strictly after locked tests, doc_gate, and push_scan (secret scan) all pass.

## model_choice
- [R-0025] Post-free-week reasoning ladder (resumes 2026-12-16; paused through 2026-12-15 while R-0029 free Ember applies): errands -> free OpenCode Go models; harder work -> DeepSeek (OpenCode, max) off-peak only (peak = Mon-Fri 06:30-09:30 and 11:30-15:30 IST, read system clock) or agy Hydrogen in peak; failing rounds -> Hydrogen high then Neon medium; review -> Opus medium; hardest only -> Neon high/xhigh sparingly.
- [R-0026] Use a 'free' model only while live gateway pricing confirms it costs $0; refuse automatically once a gateway starts charging. [check: free_model_check]

## ocr
- [R-0005] Use deterministic local scripts on CPU/GPU/NPU first; invoke AI/OCR models only where scripts fail (missing/jumbled text layers or complex tables/charts) and only with Shivam's approval for paid or subscription spend.
- [R-0017] Classify every filing by reading its pages (from page 1 until type is clear) against our own type dictionary; never rely on BSE/NSE category or headline strings for typing or keep/skip decisions.

## quota
- [R-0031] Orchestrators run on paid lanes chosen by harness_quota (never dying mid-session on a 5-hour quota); hand over below 15% of the 5-hour quota. [check: harness_quota]
- [R-0082] Never invoke paid models or paid APIs (including DeepInfra, Haiku/Sonnet/Opus API, paid OpenRouter, or paid OpenCode lanes) beyond an explicitly approved run/budget or standing ladder without Shivam's OK.

## research_method
- [R-0001] Predict any stock 6m/1y/2y ahead from reliably held data using the least information that achieves it and a few heavyweight factors; adding more data is not the goal.
- [R-0002] Prioritise factor studies (how each piece of information enters stock pricing, how fast, and by what magnitude) over endless manual database micro-optimisation.

## security
- [R-0077] Never read, move, modify, or delete `Downloads\Telegram Desktop` (his brother's) or Shivam's personal Downloads folders (Allen tests, NEET registration, Wallpapers, photo folder, stockfish zip).
- [R-0078] Hard approval gate: never delete >50 GB of critical data that is not verified on Google Drive and takes >5 hours to rebuild, and never spend on unapproved paid models, without Shivam's OK; do not interrupt him for anything else—queue other intent questions for his desk time.

## store_build
- [R-0004] Store normalized facts so a cheap model achieves Opus-quality answers via reality-data MCP; tables, extractors, and tools must scale unchanged to all NSE+BSE with no per-company hardcoding (pilot companies only teach the build).
- [R-0011] Golden order: complete raw data, finalised master question bank, schema design, pilot build, and pilot re-run passing >=95% answered plus checklist (tags, point-in-time, speed, precision) before any full-universe chunking, tagging, re-embedding, or bulk loading.

## store_write
- [R-0045] Every extracted row passes the independent row_checks.py gate (quote anchor, sector fit, own-company figure, reconciliation, scale) into verified, unverified (served only with explicit label), or quarantined (never served); when unsure, emit no row. [check: row_checks.py]
- [R-0049] Every model-extracted row stores non-null read provenance: read_model, read_gateway, read_harness, prompt_fp, and read_at (ISO timestamp).

## tickets
- [R-0043] Keep in-scope work in tasks/TASKS.md, standing rules in docs/rulings/rules.jsonl (rendered to tasks/RULINGS.md), and speculative ideas in tasks/IDEA_BOX.md with why, purpose, and review trigger.
- [R-0056] Every new task from Shivam becomes a ticket first (`task_board add`), and every commit on main names its ticket (`T-<digits>`) or explains `No-ticket: <reason>`. [check: commit-msg]

## worker_launch
- [R-0033] Architect/reviewer designs, writes locked tests, one working example, and reviews (~20-25% of code); cheap workers implement the bulk.
- [R-0034] Briefs must carry pre-gathered evidence (defect rows, exact file:line, fast check command), numbered steps, write limits, pitfalls, budget, and a stop rule; unknown methods get an architect prototype first.

(72 more live rows omitted to fit 8,000 chars)
full rows: docs/rulings/rules.jsonl
