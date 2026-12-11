# Rules draft summary (T-321 step 5a, mechanical draft)

Draft only: Ember extracted these rows mechanically from `tasks/RULINGS.md`,
`docs/rulings/RULINGS_FULL.md` (in-force wording; earlier-wording lines were used as
evidence for the live rule they became, not as separate rows),
`docs/rulings/RULINGS_VERBATIM.md` (exact words + reasons), `docs/rulings/RETIRED.md`
(status retired), AGENTS.md bold rulings, and the `Gate for ruling:` tickets in
`tasks/TASKS.md`. Neon xhigh curates next; no live rule was changed, promoted or retired here.
Store: `docs/rulings/rules_draft.jsonl` (fields in `docs/rulings/RULES_STORE.md`).

## Counts

- total rows: 128
- live rows: 118 (includes 8 core:true draft proposals)
- retired rows: 10
- gate-for-ruling ticket rows (live, enforced_by none): 5
- rows with a why_incident: 53
- rows without a why_incident: 75
- rows with an enforcer (enforced_by != none): 31
- rows with verbatim Shivam words: 35

## Rules with EMPTY why_incident (need Neon/Shivam)

- R-0001 (live): Ultimate goal: predict any stock 6m/1y/2y ahead from reliably held data, with the least information that does it; few heavyweight factors; more data is not the goal.
- R-0003 (live): Factor rewards are not fixed laws: re-run monthly, per stock/sector/regime; report the modal rewarded factors and shifts.
- R-0005 (live): Scripts first; AI/OCR only where scripts fail, with Shivam's OK.
- R-0006 (live): Objective: at least one strategy beating all 5 indices after cost/tax on 2021-25 and once-blind 2026, then recursive v2+.
- R-0009 (live): 2010+ history is in scope; the final queried store stays at most 300 GB (training/backtest stores may be larger).
- R-0011 (live): Golden order: raw data gathered, question banks finalised, schema designed, pilot built, every question re-run to at least 95% answered plus checklist, and only then the full run (chunking, then re-embedding).
- R-0014 (live): Verbatim first: store what management, officials and regulators said verbatim with source, date and speaker; the model judges at query time; XBRL stays as filed; at scale judgment and 2nd/3rd-order links come from our own compute, not Opus.
- R-0015 (live): Call statements gate; call numbers stay unverified until a held filing matches within 1%.
- R-0016 (live): A small company's data sits in its annual report, quarterly results, credit ratings and ad hoc announcements (orders, material gain/loss, audit, management change): read those first.
- R-0018 (live): A subsidiary's store keeps its parent's call transcripts, labelled.
- R-0019 (live): Brokerage reports: stated facts only, never targets or ratings.
- R-0020 (live): Each policy maps to the companies it touches (for/against/neutral), with why and a figure where possible; other-language official text only when no English version exists.
- R-0022 (live): Bank rulings bind: diff rebuilds against the frozen 1,901-question bank; an undated question means as_of 2026-10-19; report hand-read scores only; the approved 1,305-question pilot10 set stands.
- R-0023 (live): Proxy is the last resort and is reported apart from real answers; never loosen a grader to raise a score.
- R-0024 (live): Unpublished data: the answer says 'data not found' with what was searched, plus the nearest supporting point labelled as such.
- R-0026 (live): Free models only while they are free.
- R-0027 (live): No headless Opus unless Shivam asks.
- R-0032 (live): Checker chain: Ember, then Sonnet high, then agy Hydrogen high, then Opus medium, then Neon high.
- R-0033 (live): Claude reviews, workers build; Opus writes about 20-25% (design, tests, review, one working example).
- R-0035 (live): Check a finished worker on Opus's own tests and sample, log it, then merge.
- R-0036 (live): No pilot bank reasoning to workers.
- R-0037 (live): Page-reading subagents: batches of 8 pages, under 100k context, Haiku medium.
- R-0040 (live): At most 4 code workers at once; data jobs run on idle machines.
- R-0041 (live): Branches are merged or deleted within 24 hours.
- R-0043 (live): Tickets hold in-scope work; standing rules live in the rulings files; ideas go to tasks/IDEA_BOX.md with why, purpose and review trigger.
- R-0045 (live): Every extracted row passes row_checks.py: verified, unverified (served labelled) or quarantined (never served); unsure means no row.
- R-0046 (live): Score only on frozen sets; the s20 exam set gives the reported score; structural rules only, not per-company fixes.
- R-0048 (live): An output with 2 passes is graded every 5th checkpoint; annual reports, results and anything just fixed or failing are graded at every checkpoint.
- R-0052 (live): Every worker start names permission, and it is read back.
- R-0053 (live): No session-length limit (sessions have no context limit).
- R-0056 (live): A new task from Shivam becomes a ticket first (task_board add); a commit on main names its ticket (T-<digits>) or says No-ticket: <reason>.
- R-0057 (live): Log every worker and apply the lessons to the next brief.
- R-0058 (live): Bring ranked ideas from measurements, unprompted.
- R-0059 (live): Idle RAM/CPU means start useful work (RAM under 90% or CPU under 70% used); report compute waste.
- R-0061 (live): Run ledger: log every run of every model; answers say why raw SQL was used; report overfit at once.
- R-0062 (live): Journal: add a tasks/JOURNAL.md entry (work, what worked, what failed and why, fixes) at 400k context and at wrap-up; read the latest entry at start.
- R-0063 (live): Full authority: Claude merges and pushes main on its own judgement after tests, docs and push_scan pass.
- R-0065 (live): Retiring a rule: add a dated row (wording, reason, replaced-by, scope) to docs/rulings/RETIRED.md; doc_gate refuses retired wording stated as current in a live doc (history lines carry '(retired <date>: see RETIRED.md)').
- R-0066 (live): Code takes its worker/reader model choice from harness_quota chains, not its own defaults.
- R-0067 (live): Weekly Ember clean-up: stale_sweep.py only proposes closing moot tickets and archiving stale plans/designs; Shivam approves ('ok'); it changes nothing.
- R-0068 (live): Raw files only on Drive: download, write the database, delete the local copy after a Drive hash check; test fetches stay local until raw_to_drive; tools/trackers on local, Drive or GitHub only, no cloud until deployed.
- R-0074 (live): Speech/OCR: Roman Hinglish for Hindi/Hinglish speech; OCR by Kilo Dots, else Haiku (bad text layer only; HP gone).
- R-0076 (live): Stores live on the C: SSD.
- R-0079 (live): Never print or copy keys.
- R-0080 (live): Never read D:\Shivam_Private\Manual Dumps or send it anywhere.
- R-0081 (live): Never put amounts in the repo or the decision log.
- R-0082 (live): Never use paid models beyond an approved run without Shivam's OK (covers DeepInfra and Haiku beyond an approved run).
- R-0084 (live): Reports as HTML, lists as Excel/PDF; explain with real questions, not codes; state failures plainly with sample sizes.
- R-0085 (live): Ticket truth is synced on every change (ticket board from task_board plus the post-commit hook).
- R-0086 (live): After every answer run, produce Excel + CSV in reports.
- R-0087 (live): No spend reports: work until Shivam says stop.
- R-0089 (live): tasks/FRAMEWORK.md is the authority file and overrides the agent guide where they disagree: cash-only long book, risk limits, benchmark, proof rules and the order of work; moat/ENI/ripple seeds stay set aside until a tested strategy beats them.
- R-0090 (live): Sector labels: our own label from segment revenue first, BSE as separate coarse columns, resolve companies by ISIN never by symbol.
- R-0091 (live): Start here and read nothing else first: RULINGS.md and STATE.md, the latest JOURNAL entry, then only the brief and the files it names; do not survey the repo or read tasks/archive, .tmp or job folders unless the task names them.
- R-0092 (live): Colab MCP is switched off on both machines (10 Dec 22:55 IST); Colab work goes through the Drive job queue (colab_jobs.py, docs/COLAB.md); retired harnesses (dsh, agy-worker, gemini-worker) are never reported as missing.
- R-0093 (live): Finish one step per session, commit it, and write the next action into tasks/STATE.md; scripts print summaries and details go in files.
- R-0094 (live): Fast fix loop: a fix round is scoped (--only selector; v2.observations, filing_events and driver_claims --repair into a copy of --baseline), gated by regress against the hand-graded golden sets; merge only at zero newly broken RIGHT rows.
- R-0095 (live): Before any store build, rebuild, recheck or large computation, follow docs/SSD_WRITE_PROTOCOL.md (SSD wear rules).
- R-0096 (live): Research path: Prove = 2021-2025, Live = all of 2026; strategy kill at drawdown over 8%, portfolio drawdown limit 5% (8% only in a falling market); forward_backtest reads the t260_v3 panel by explicit --panel.
- R-0097 (live): A new rule here needs a repeat failure and a check that enforces it; once a check enforces a rule, shorten its text here.
- R-0100 (live): Read stores through reality-data / reality_engine.db.readonly.connect_ro, never a bare sqlite3.connect; keep statements bounded and never run correlated subqueries or unindexed GROUP BY over document_chunks; delivered facts live in business_model_profiles/financial_metrics/model_explainer_rankings, raw_documents are audit/replay only.
- R-0101 (live): All-peers ensemble: FF5 is one peer, not the trunk; factor/statistical, macro/policy, business-quality and supply-chain lens families all compete for weighting; price/volume cutoffs exclude plain noise.
- R-0103 (live): Continuous self-correction at EOD + event (not intraday noise): per-scrip learned noise floor, not a global cutoff; each batch re-ranks lenses and updates the substrate; reasoning is always revisable.
- R-0104 (live): Structural theory milestones are never pruned (half-life INF); model rankings are stored per stock/sector/geography/time+conditions and investor-majority type, since the dominant explainer differs by who drives price.
- R-0105 (live): Embeddings compete and decay by explanation weight; sparse MoE gating fires only some pathways per ask; temperature controls explore vs exploit; log lens_activation_log(temperature, fired_lenses).
- R-0106 (live): Graceful fallbacks: search = FTS5 + local_dense (bge-small) + seed_dense fused by RRF (paid_dense 4096-d only with REALITY_DATA_ALLOW_PAID_EMBED=1 and only when seed_dense found nothing; FTS alone when no dense leg loads); OCR = RapidOCR DirectML/CUDA else CPU; blocked endpoints fail closed without Playwright.
- R-0107 (live): Every raw_documents record stores source_url, published_date and fiscal_period; document_chunks retain timestamp_start_sec/_end_sec for audio/video diarization.
- R-0108 (live): Deterministic agent tools: any lens is a typed Pydantic tool (reality_engine/agent/schemas.py contract, persisted by db/repository.py); never free-text graph/lens creation.
- R-0109 (live): Strict solvency gate (secondary): after ensemble ranking, filter out promoter pledge over 15% OR interest coverage under 2.5x OR D/E over 1.5x before thesis synthesis. (retired 2026-12-11: see RETIRED.md)
- R-0111 (live): Trust layer before substrate reads: exclude substrate_quarantine rows and all *_demo/seed_*_demo tables before presenting substrate rows to a model; quarantine never deletes source rows; degradation counts are reported alongside answers, never hidden; peer_graph drops near-constant features and refuses neighbours below MIN_ACTIVE_FEATURES.
- R-0124 (live): Gate for ruling (T-158): Unpublished data (9 Nov): the answer says 'data not found' with what was searched, plus the nearest supporting point labelled.
- R-0125 (live): Gate for ruling (T-184): Run ledger (11 Nov): log every run of every model (DEVELOPER_GUIDE s7); answers say why raw SQL was used; report overfit.
- R-0126 (live): Gate for ruling (T-206): Journal (13 Nov): add a tasks/JOURNAL.md entry (work, what worked, what failed and why, fixes) at 400k context and at wrap-up.
- R-0127 (live): Gate for ruling (T-265): Until 15 Dec (9 Dec): most work on Muse Ember 1.1 free (OpenCode kilo/meta/muse-ember-1.1:free; Muse Code CLI); no DeepSeek worker runs this week.
- R-0128 (live): Gate for ruling (T-266): Full authority (9 Dec): Claude merges and pushes main on its own judgement after tests, docs and push_scan pass.

## Core:true rows in this draft (proposal for Neon to confirm)

- R-0011: Golden order: raw data gathered, question banks finalised, schema designed, pilot built, every question re-run to at least 95% answered plus checklist, and only then the full run (chunking, then re-embedding).
- R-0047: Never block reading: all doc types read and load; a graded sample over 10% W+J loads unverified; block only if over 10% of the database is corrupt; Claude fixes.
- R-0050: No docs, no merge: every touched doc is updated in the same change, stale copies are archived, and a session close runs the doc sweep plus data inventory.
- R-0077: Never touch Downloads\Telegram Desktop (his brother's) or Shivam's personal Downloads folders.
- R-0078: Ask Shivam only for paid models beyond the ladder, or deleting over 50 GB of critical data not on Drive that takes over 5 hours to rebuild; queue other intent questions for his desk time.
- R-0079: Never print or copy keys.
- R-0080: Never read D:\Shivam_Private\Manual Dumps or send it anywhere.
- R-0082: Never use paid models beyond an approved run without Shivam's OK (covers DeepInfra and Haiku beyond an approved run).

## Notes for curation

- The 5 `Gate for ruling:` ticket rows intentionally restate their live rule (T-158/T-184/T-206/T-265/T-266 in tasks/TASKS.md); merge or keep with curation.
- T-206 and T-265 ticket titles are truncated in tasks/TASKS.md; their rule text was completed from RULINGS_FULL/tasks/RULINGS.md and both refs are listed.
- Rows whose sources name no failure/incident keep why_incident empty on purpose; nothing was invented.
- `boundary_proposal`/`test_proposal` are filled only where a machine check is obvious from the source text.
