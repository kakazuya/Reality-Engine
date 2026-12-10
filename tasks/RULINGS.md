# Shivam's rulings (max 8,000 chars)
`[check]` = enforced by code; full wording `docs/rulings/RULINGS_FULL.md`.
## Goal and scope
- Ultimate goal (8 Nov): predict any stock 6m/1y/2y ahead from reliably held data, least information that does it; few heavyweight factors; more data is not the goal. Focus (5 Dec): after the T-242 tail most time goes to factor studies (the core): how information reaches price (how fast/how much). Factor rewards are not fixed laws (10 Nov): re-run monthly (14 Nov), per stock/sector/regime; report the modal rewarded factors and shifts.
- Store facts so a cheap model answers like Opus via `reality-data`; scales unchanged to all NSE+BSE. Scripts first; AI/OCR only where scripts fail, with his OK.
- Week objective (9 Dec, `tasks/OBJECTIVE.md`): >=1 strategy beating each of 5 indices after cost/tax on 2021-25 and once-blind 2026, then recursive v2+. Anchor: revenue/profit growth 6m-2y. Drawdown vs Midcap 150/Smallcap 250, not Sensex (10 Dec). Rules are guides, not physics. No trial cap; post-mortem every trial. 2010+ OK; store <=300 GB.
- Golden order: raw data, banks, schema, pilot, re-run to 95% answered + checklist, only then the full run.
- Scope is query AND compute: an unstated number is a formula. Empty store = not extracted, never "not held" before checking `tasks/DATA_INVENTORY.md` and raw text; read results tables' QoQ/YoY columns before calling a quarter missing. Verbatim first (8 Nov): store what management, officials and regulators said verbatim with source, date, speaker; the model judges at query time; XBRL stays as filed. At scale: our compute, not Opus. Calls (24 Nov): statements gate; call numbers unverified until a held filing matches within 1%.
- Documents (7, 17 Nov): a small company's data sits in its AR, results, ratings and ad hoc announcements (orders, gains/losses, audit, management): read those first. Type documents by their pages, not the exchange's category. Parent calls (18 Nov): a subsidiary's store keeps its parent's call transcripts, labelled.
- Brokerage: facts only, no targets. Policy maps to companies touched (for/against/neutral), why, a figure. W7 graph (10 Dec): on a policy/world event/black swan, spot who gains or loses, size the 6m-2y gain; test as event study. Banks: rulings bind (frozen 1,901 bank); undated = `as_of` 2026-10-19; hand-read scores only; proxy last, reported apart; never loosen a grader. Unpublished data: 'not found' + what was searched + nearest point.

## Models and keys
- Ladder after 15 Dec (5 Dec): errands -> free Go; harder -> DeepSeek (OpenCode, max) off-peak (peak Mon-Fri 06:30-09:30, 11:30-15:30 IST) / agy Hydrogen peak; failing -> Hydrogen high, then Neon medium; review -> Opus medium. Free only while free [check: free_model_check]. No headless Opus unless asked. Reading: Kilo free models that passed.
- Until 15 Dec (9 Dec): all work on free Muse Ember 1.1, max effort: workers, readers, graders, deck re-reads (10 Dec); no DeepSeek/other model without asking; tasks Meta>Go>Zen, else Go>Zen>Meta (10 Dec). AR atoms (T-313, 10 Dec): Ember is the main reader; Colab A100 only supplements, never holds reading. Orchestrators: paid lanes by `harness_quota`, hand over <15% 5h. Checks: Ember, Sonnet high, agy Hydrogen high, Opus medium, Neon high.

## How we work
- Claude reviews, workers build; Opus writes ~20-25% (design/tests/review/example). Briefs per `worker-brief-merge` (evidence/steps/limits/stop rule); unknown method -> Opus prototype first. Check a finished worker on Opus's own tests and sample, log, merge [check: worker_review] [check: merge_tests]. No pilot bank reasoning to workers. Page-reading subagents: batches of 8 pages, under 100k context, Haiku medium.
- Stores (16-17 Nov): per-part repairs; one full audited rebuild allowed (9 Dec, silos, least SSD wear); fixes by priority; Claude codes stores. Lean: only what stops a past failure. Max 4 code workers; data jobs on idle machines. Branches merged or deleted in 24 h.
- One task, one worker session; Opus reviews each round. Tickets = in-scope work; rules here; ideas to `tasks/IDEA_BOX.md` (why/purpose/trigger) (12 Nov).
- Architecture (8 Nov): authors never check own code; every extracted row passes `row_checks.py` (`verified`/`unverified` served labelled/`quarantined` never served); unsure = no row. Score only on frozen sets (10 Nov); s20 gives the reported score. Structural rules only. Never block reading (26 Nov): all doc types load; graded sample >10% W+J loads unverified; block only if >10% DB corrupt; Claude fixes. 2 passes = grade every 5th ckpt. [check: read_gate] Rows carry read provenance.
- No docs, no merge; doc sweep + data inventory at session close, for every agent. [check: doc_gate] Start files: STATE 4,000, this 8,000, AGENTS 150 lines. Every worker start names `permission`. [check: start gate] No session limit (9 Nov).
- Watch every running job (finish, stall, errors); check real progress before reporting; review a finished worker at once. [check: T-050 stop hook] Heartbeat: `docs/HEARTBEAT_MANAGER.md`.
- A new task from Shivam becomes a ticket first (`task_board add`); commits on `main` name a ticket. [check: commit-msg]
- Log every worker; apply lessons to next brief. [check: worker_review] Bring ranked ideas unprompted. Idle RAM/CPU = start useful work. Decide what you can; never argue rulings.
- Run ledger: log every model run; report overfit at once. Journal (13 Nov) at wrap-up; read latest at start. Full authority (9 Dec): Claude merges and pushes main on its own judgement after tests, docs and push_scan pass.
- One home per fact (10 Dec): each rule, model pick, design and plan lives in one file; others link, never copy. [check: doc_gate]
- Retiring a rule (10 Dec): row in `docs/rulings/RETIRED.md` (wording/date/reason/replaced-by/scope); `doc_gate` refuses retired wording stated as current in live docs. [check: doc_gate]
- Code model choice (10 Dec): scripts take worker/reader models from `harness_quota` chains, not own defaults. [check: harness_quota]
- Weekly Ember clean-up (10 Dec): `stale_sweep.py` proposes closing moot tickets/archiving stale plans/designs; Shivam approves ('ok'); it changes nothing. [check: stale_sweep]
- Caps stay (10 Dec): RULINGS 8,000, STATE 4,000 chars; shorten by moving history out, never dropping who/what a line covers. [check: doc_gate]

## Data and machines
- Raw files only on Drive (7 Nov): download, write the DB, delete the copy after a Drive hash check; tests local till `raw_to_drive`. `raw\user_research` too (27 Nov); tools local/Drive/GitHub, no cloud till deployed.
- Move (5 Dec, to >=10 Jan 2027): laptop `agavaibh` main, PC helper, MSI optional; work only in `C:/Users/warri/Downloads/Info_Diffusion_Model` [check: load_context]; agents via T3 `delegate_task`; parallelise, no avoidable delay. PC: no big local LLM (4 Dec), RAM <=5 GB, no big DB builds on 91%-worn SSD (9 Dec); laptop use fully, no SSD cap while wear <1% (300 TBW; at 1% he decides) [check: ops_gate]. Speech/OCR (4, 17 Nov): Roman Hinglish; Kilo Dots else Haiku. No PostgreSQL. Stores on C: SSD (18 Nov). Never touch `Downloads\Telegram Desktop` or personal Downloads.

## Never
- Ask Shivam only (9 Dec) for paid models beyond the ladder, or deleting >50 GB critical data not on Drive that takes >5 h to rebuild; queue intent questions for his desk time. Never: print or copy keys; read `D:\Shivam_Private\Manual Dumps` or send it anywhere; put amounts in the repo or decision log; use paid models beyond an approved run without his OK.

## Telling Shivam
- Replies: plain full sentences, proper Indian English, never Roman Hinglish/Devanagari (10 Nov) or caveman; explain before asking (8 Dec). Reports HTML; lists Excel/PDF; real questions not codes; failures with sample sizes. Ticket truth synced each change (8 Nov) [check: task_board + post-commit hook]. Answer runs: Excel+CSV. No spend reports. Progress: Drive control room hourly; 21:00 thread 'Summary for the project of <date>' (9 Dec).
