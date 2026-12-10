# Curation notes 2026-12-11 — Neon xhigh batches 1+2 (T-321 step 5c)

Verbatim copies of the notes beside the Neon batch outputs, headed.

## Batch 1 notes

# Batch 1 Curation Notes (T-321, Neon Consult #1 of 2)

## 1. Duplicates & Overlaps
- **5 gate-ticket duplicates merged**: `R-0124` (T-158)->`R-0024`; `R-0125` (T-184)->`R-0061`; `R-0126` (T-206)->`R-0062` (batch 2 Journal row; drops stale `400k context`); `R-0127` (T-265)->`R-0029` (drops retired `most work`/`kilo`, `RETIRED.md:19`); `R-0128` (T-266)->`R-0063`.
- **`R-0078` vs `R-0082`**: Overlap on paid spend; kept both `core: true` so `R-0082` fences paid API clients directly and `R-0078` fences >50 GB unbacked deletes plus non-urgent interruptions.

## 2. Conflicts & Drift vs Current Practice (11 Dec)
- **`R-0031` ("paid orchestrators / no Ember orchestrators") — `propose_retire`**: Superseded 11 Dec by `T-317` Blueprint+Tripwire (`DECISION_LOG:931`: stateless Neon consults, zero-token scripts, Sonnet/Hydrogen audits, **dumb Ember relay with zero design authority**). Retain `<15%` 5h-quota handover for paid threads in `harness_quota`.
- **`R-0055` (55-min heartbeat) — `propose_retire`**: Paused 11 Dec (`DECISION_LOG:931`, `T-318`); replaced by zero-token watchdogs + in-thread wakes.
- **`R-0025`/`R-0028` vs `R-0029` (DeepSeek/Kilo ban through 15 Dec)**: Fixed draft `R-0025` ("from 15 Dec") to **resumes 2026-12-16** (`RULINGS_VERBATIM:199`). Through 15 Dec, `R-0029` bans DeepSeek workers, Kilo for Ember, and Zen (permanent); `T-317` Neon consults and audits sit outside the worker pool (`neo_hydrogen` reserved for Neon until 13 Dec 03:22 IST).
- **`R-0096` vs `R-0007`/`R-0008`/`R-0010` — `propose_retire`**: 8% hard kill and stale `t260_v3 --panel` quirk contradict Midcap 150/Smallcap 250 drawdown grading (`R-0007`), guides-not-physics (`R-0008`), and 2010–15/H1 2027 blind holds (`R-0010`).
- **`R-0101`, `R-0103`, `R-0104`, `R-0105` vs `R-0089` — `propose_retire`**: Pre-FRAMEWORK `AGENTS.md` aspirational designs (moat/ripple ensemble, EOD self-correction, MoE embeddings) conflict with `R-0089` and confuse briefs.
- **Minor drifts**: `R-0021` allows W7 sector event features (`T-315`, `DECISION_LOG:924`); `R-0040`'s 4-worker cap came from MSI RAM; `code_worker_limit` (`R-0040`), `start gate` (`R-0052`), and `T-050` (`R-0054`) guarded retired `dsh`/`hp_worker` and need verification on T3 `delegate_task`.

## 3. Top 5 Unguarded Rules Most Likely to Break Next
1. **`R-0010` (Blind periods 2010-15, H1 2027; 1x 2026)**: Colab/Plan 13/W3 jobs use 2010+ data (`R-0009`). *Fix*: shared 25-line date-guard in `factor_weights`, `forward_backtest`, `strategy_runner`, and Colab builders enforcing `2016-01-01..2025-12-31` unless a locked blind-unlock receipt is supplied, plus 1x-per-hash 2026 check.
2. **`R-0029` (Never Zen; Ember max through 15 Dec)**: Zen broke 3 jobs on 10 Dec; `doc_gate` checks docs only. *Fix*: 20-line guard in `harness_quota` + static pytest blocking `@zen`/`opencode-zen` permanently and DeepSeek/Kilo/non-max launches through 15 Dec.
3. **`R-0079` (Never print/copy keys)**: Autonomous pushes (`R-0063`) and auth debugging lack hooks (`push_scan` is manual). *Fix*: wire `push_scan` into `pre-commit` + `pre-push`, plus PreToolUse block on `.env`/`Env:` dumps.
4. **`R-0082` (Never use paid models/APIs without OK)**: Free gateways 410/429; `T-010` open. *Fix*: finish `T-010` fail-closed API wrapper requiring `REALITY_ALLOW_PAID_API=1` + budget cap.
5. **`R-0044` (Authors never check own code)**: Dumb Ember relay could ask author session to self-check. *Fix*: 10-line check in OS-locked merge script asserting `worker_reviews.jsonl` `PASS` with `checker_session_id != author_session_id`. *(Also cheap: PreToolUse path-denylist for `R-0080`/`R-0077`, `git stash` block for `R-0110`.)*

## 4. NEEDS_SHIVAM List (12 rows + 3 retire confirmations)
- **`R-0001`**: 8 Nov incident behind "least info / few heavyweight factors"?
- **`R-0015`**: 24 Nov incident behind call-statement gate and +/-1% filing match?
- **`R-0020`**: 10 Nov incident behind directional policy maps and English-first PIB?
- **`R-0024`**: 9 Nov incident behind searched-sources + nearest-point format (`T-158`)?
- **`R-0036`**: 4 Nov incident behind banning pilot-bank reasoning from workers?
- **`R-0058`**: 10 Nov incident behind "bring ranked ideas unprompted"?
- **`R-0081`**: Does "never put amounts" ban only personal portfolio figures or also small API costs in `DECISION_LOG`?
- **`R-0109`**: Origin of 15% pledge / 2.5x IC / 1.5x D/E; hard gate or `R-0008` guide; banks/NBFCs exempt?
- **`R-0101`, `R-0103`, `R-0104`, `R-0105`**: Confirm retiring 4 pre-FRAMEWORK `AGENTS.md` design rules.
- **Retire confirmations (`R-0031`, `R-0055`, `R-0096`)**: Confirm retiring paid-orchestrator wording (keep `<15%` handover), 55-min heartbeat, and 8% kill / `t260_v3` flag (and whether 5%/8% portfolio DD guide retires).

## Batch 2 notes

# Batch 2 Curation Notes (T-321)

## 1. Duplicates & Overlaps
- **Merged:** `R-0069` (`raw\user_research` to Drive) -> `R-0068`; `R-0075` (no PostgreSQL) -> `R-0099`.
- **Distinct overlaps:** `R-0090` (sector labels) links to `R-0098` (ISIN anchor); `R-0039` (lean tooling) pairs with `R-0097` (rules governance).
- **Cross-batch:** Gate-ticket `T-206` (`tasks/TASKS.md:17`, likely Batch 1) duplicates `R-0062` (`JOURNAL.md`); deduplicate on merge.

## 2. Rules Contradicting Current Practice
- **`R-0037` (`propose_retire`):** Hardcodes `Haiku medium` for 8-page subagents, conflicting with Ember week (9–15 Dec), paid-Haiku limits, and `harness_quota`. Ask Shivam to retire or keep only `<=8 pages / <100k context` with model from `harness_quota`.
- **`R-0074`:** Speech Roman Hinglish (4 Dec) stays live, but `Kilo Dots else Haiku` (17 Nov) conflicts with revoked Kilo keys (`JOURNAL:440`), paid-Haiku limits, and `harness_quota`.
- **`R-0038`:** `Claude codes stores` (16 Nov) conflicts with Blueprint+Tripwire (`DECISION_LOG:931`: Ember builds, Sonnet/Hydrogen audit).
- **`R-0004`:** 6 Nov "cheap model like Opus" was recalibrated 5 Dec (`RULINGS_VERBATIM:108`: Hydrogen/Neon-medium finding facts suffices; focus on factor studies).
- **`R-0062`:** `tasks/RULINGS.md:25` dropped `at 400k context` while `RULINGS_FULL:36` and `JOURNAL:3` retain it.
- **Overclaimed checks:** `tasks/RULINGS.md:26` marks `R-0064` `[check: doc_gate]`, but `doc_gate` checks retired wording, not copied live facts. `substrate_hygiene.apply` (`R-0111`) builds quarantine without gating consumer reads.

## 3. Top 5 Unguarded Rules Most Likely to Break Next
1. **`R-0100` (`connect_ro` / `reality-data` only; no bare `sqlite3.connect`; bound `document_chunks` queries):** T-255 leaked test rows into live `equity_intelligence.db`. *Fix:* AST rule in `ssd_write_lint.py` banning bare `sqlite3.connect(` outside allowlisted DB modules + `conftest.py` `REALITY_DATA_ROOT` guard.
2. **`R-0113` (<=2 snapshots; prune `raw_*`/`stage`/`*.building`; Drive `rclone check` before delete):** C: filled up 10 Dec; W1 builds silos daily. *Fix:* finish T-323 in `doc_gate.py --sweep` + `rule_guard.py` guard on >50 GB deletes without a Drive receipt.
3. **`R-0049` (5 read-provenance columns on model-extracted rows):** Active Ember runs can silently omit revamp metadata. *Fix:* 10-line NOT NULL check in `row_checks.py`.
4. **`R-0098` (ISIN anchor + `symbol_isin_history`):** Truncated `symbol_isin_history` broke joins 6 Dec (`JOURNAL:445`). *Fix:* locked pytest in `tests/data_audit/` verifying 0 malformed ISINs and continuous joins across `isin_rekey_log`.
5. **`R-0111` (Exclude `substrate_quarantine` & `*_demo` on model reads):** W7 readers can omit the filter (as 4 synthetic macro events proved). *Fix:* filtered helper/view in `db/readonly.py` + 1 pytest asserting quarantined/`*_demo` invisibility.

## 4. Retired-Wording Leaks & Stale Live Docs
- **Draft fixes:** All 10 retired rows (`R-0114..R-0123`) omitted `RETIRED.md`'s `Replaced by` column and kept Markdown-escaped `\|`; fixed in `batch2_out.jsonl`.
- **`tasks/TASKS.md:24` (T-265):** `most work on Muse Ember 1.1 free (OpenCode kilo/meta/muse-ember-1.1:free)` evaded `R-0118` (`most work on free Muse Ember`) and keeps retired Kilo Ember (9 Dec). Broadened `R-0118` regex to `most work on (?:free )?Muse Ember`.
- **`AGENTS.md` stale lines:** Line 56 lists `vector_index_qwen8b*` as live right after stating F33 archived them; line 64 routes pilot OCR to the gone HP laptop; line 49 keeps `strategy kill at DD > 8%` (amended 9–10 Dec).
- **`docs/rulings/RULINGS_FULL.md:20–23`:** Header says `## In force` but stays frozen at 5 Dec (pre-Ember).

## 5. `NEEDS_SHIVAM` List (10)
1. **`R-0014`:** Failure behind 8 Nov 'verbatim first + XBRL as filed'?
2. **`R-0019`:** Incident behind 8 Nov brokerage facts-only rule, or extension of 29 Oct consensus ruling?
3. **`R-0039`:** Bloat incident behind 'Lean: only what stops a past failure'?
4. **`R-0062`:** Repeat failure behind 13 Nov `JOURNAL.md` ruling (T-206)?
5. **`R-0086`:** Gap behind 8 Nov Excel+CSV after every answer run?
6. **`R-0087`:** Trigger behind 3 Nov 'no spend/console reports'?
7. **`R-0092`:** Failure behind switching off `colab-mcp` at 10 Dec 22:55 IST?
8. **`R-0097`:** Date/incident behind `AGENTS.md:51` ('repeat failure + check; shorten once enforced')?
9. **`R-0106`:** Spend/empty-fetch incident behind `REALITY_DATA_ALLOW_PAID_EMBED=1` and Playwright fail-closed?
10. **`R-0107`:** Failure behind `AGENTS.md` rule 9 (Multimodal Attribution)?
