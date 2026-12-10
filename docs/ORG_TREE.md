# Orchestration: Blueprint + Tripwire (T-317)

Adopted by Shivam on 11 Dec 2026, 04:25 IST. Design by Gemini 4 Neon xhigh (critical review in the T3 thread "Neon xhigh critical review: tree orchestration + ticket desk, inbox, ..."), executed by Claude. This file is the one home of the orchestration design; scripts have their own pages under `docs/ops/`.

## Why it replaced the old setup
Measured on 10 Dec (03:30 IST) to 11 Dec (03:00 IST): three or four parallel paid orchestrator threads (W1, W3+W5, W7) plus a 55-minute model heartbeat in its own thread. Results: 1.17 billion Claude tokens (1.15 billion of them cache reads), at least 7 handovers, two W1 orchestrators running at once, one commit that swallowed another's staged merge, 3 long runs killed by Muse's 300-second cap, a worker stalled 2 hours on exhausted Zen and Go quota without its parent noticing, and docs stale for about 5 hours. Three always-on paid managers need about 72 orchestrator-hours a day; about 19.5 were left across all paid lanes.

## The design
```
Neon xhigh architect (stateless consult, never an always-on thread)
  writes per milestone: spec + LOCKED acceptance tests + allowed_files + invariants
        |
Foreman + watchdog scripts (0 tokens): queue, rules injection, detached jobs,
  T3 state checks every 10 min, ONE locked merge path to main
        |
Ember workers (free) -> 0-token gate: locked tests untouched? allowed files only?
  tests, doc_gate, push_scan, invariants pass?
        | pass
Sonnet/Hydrogen one-off diff audit (~5-10k tokens): MATCH / DRIFT / BREAK
        | MATCH -> merge_main.py      DRIFT or 2 failures -> wake Neon to fix the blueprint
```
- **Architect** (Neon xhigh): wakes only on a new milestone, a DRIFT verdict, two failed attempts on one ticket, or a broken research assumption. Reads a briefing packet of at most about 6 KB, never whole threads.
- **Two blueprint kinds**: engineering (strict file list, locked tests) and research (3 to 5 falsifiable hypotheses run in parallel, returned as a one-page comparison table).
- **Delegation depth**: 2 by default (dispatcher to worker). Depth 3 only for read-only fan-out (for example a harvest of threads).
- **Paid models never idle in a thread.** No keep-warm pings: VP-style threads that stayed alive are what burned the Claude week.

## Rules and tickets are the fences (Shivam, 11 Dec)
Tickets and standing rules matter more than code tests: each was raised after a real failure. Ember drafts rule rows with Shivam's words and the incident; Neon xhigh curates them into boundaries, locked tests and blueprint constraints; scripts enforce them. Every child brief gets a `Rules:` block from `rules_for.py` (core hard limits always, then matching rules, each with its why). Policy-rule retirements wait for Shivam's ok. Store and flow: `docs/rulings/RULES_STORE.md`.

## Pieces and where they are documented
| Piece | Ticket | Page | Status (11 Dec) |
|---|---|---|---|
| Locked merge gate `merge_main.py` | T-317 | `docs/ops/merge_main.md` | merged 7811cca4 + `--carry` |
| Detached job runner `run_detached.py` | T-317 | `docs/ops/run_detached.md` | merged; Task Scheduler launcher survives a Muse session end (live test 11 Dec: 6-min job finished) |
| Zero-token watchdog `tree_watch.py` (replaces the 55-min heartbeat, paused 11 Dec 03:25 IST) | T-318, T-320 | `docs/ops/tree_watch.md` | merged (dry-run; not yet scheduled) |
| Neon quota reservation in `harness_quota.py` | T-317 | `docs/HEARTBEAT_MANAGER.md` | merged 39b0b1e5 |
| Dumb Ember relay (`foreman_dispatch.py` queue -> `delegate_task`, no design authority) | T-318 | `docs/ops/foreman_dispatch.md` | built 11 Dec (branch `t3/foreman-dispatch-queue`, tests green); relay thread not started |
| Rules store `rules.jsonl`, `rules_for.py`, `render_rulings.py` | T-321 | `docs/rulings/RULES_STORE.md` | curated by Neon (111 live, 12 core, 8 retire proposals, 22 NEEDS_SHIVAM); rules_for reads rules.jsonl; tasks/RULINGS.md not yet switched |
| Front desk (tickets + Shivam's answers) `front_desk_intake.py` | T-319 | `docs/FRONT_DESK.md` | merged b31e7a71; thread not started |
| Docs keeper (wakes on `docs_dirty.flag` + non-keeper commits) | T-320 | `docs/ops/tree_watch.md` | gate merged; keeper thread not started |
| Colab priorities + blind guard | T-322 | `docs/COLAB.md` | merged; P2 OCR queued; P0 forecaster lacks Drive inputs; runner needs notebook refresh |

## Quota
- Gemini 4 Neon has no quota window of its own: it shares the Antigravity Neo `gemini-5h` / `gemini-weekly` windows with Neo Hydrogen. One xhigh consult measured about 0.5% of the week. `harness_quota` reserves the `neo_hydrogen` lane for Neon until 13 Dec 03:22 IST.
- Neon budget until that reset: about 19 consults; at most 3 on the night of 11 Dec; 6 kept for tripwires.

## Blind periods (unchanged, enforced in code)
No outcomes, labels or training on 2010-2015 or H1 2027; never tune on 2026 (seen 3 times). Training windows are 2016-2025. See `reality_engine/research/` blind-period guard and FACTOR_LOOP rule 7.
