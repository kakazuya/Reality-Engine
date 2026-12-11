# Retired rule wording (T-316, Shivam 10 Dec 2026)

One home per fact: when a rule changes, the old wording goes here with the date retired and the reason
("attach a date and reason as well so we know the context"), and `doc_gate` refuses a live doc that still
states retired wording as current. A line that is history, not current guidance, carries the marker
`(retired <date>: see RETIRED.md)` and is allowed. This file itself, `tasks/archive/`, `docs/ledgers/`,
`docs/rulings/RULINGS_VERBATIM.md`, `docs/rulings/RULINGS_FULL.md`, `docs/state_history/` and dated
historical findings are not gated.

Columns: retired wording (a regex, case-insensitive; `\|` is a literal pipe in the table) | date retired |
reason | replaced by (the one home) | scope (live-doc paths the wording applies to; `*` = all live docs).

| Retired wording | Date retired | Reason | Replaced by | Scope |
|---|---|---|---|---|
| `--primary mimo-v2\.6-flash-free@zen` | 2026-12-10 | Deck re-read switched to free Muse Ember 1.1 (10 Dec); the mimo pick is paused until 16 Dec (audit DOCS_ember_audit) | `tasks/RULINGS.md` (Models and keys) | * |
| `mimo-v2\.6-flash-free@zen as primary\|accepted mimo.*as primary\|orchestrator accepted mimo` | 2026-12-10 | Same as above: mimo was accepted as deck primary before the 10 Dec Ember pick | `tasks/RULINGS.md` (Models and keys) | * |
| `(default\|primary).{0,40}longcat-2\.5\|default LongCat\|LongCat 2\.5.*default` | 2026-12-10 | LongCat was the deck/AR reader default before the free week; `longcat-2.5-free` was withdrawn (HTTP 410) and no default run may use these ids until a reader passes the gate | `tasks/RULINGS.md` (Models and keys); `reality_engine/scripts/harness_quota.py` chains | * |
| `(default\|second\|primary).{0,40}step-5-preview` | 2026-12-10 | StepFun was the deck second reader before the free week; a default run must not pick it this week | `tasks/RULINGS.md` (Models and keys) | * |
| `most work on free Muse Ember` | 2026-12-10 | Condensed wording lost scope: the rule covers workers, readers, graders and vision/deck re-reads, and no other model without asking | `tasks/RULINGS.md` (Models and keys) | * |
| `(run\|runs\|start\|starts\|through\|via).{0,30}deepseek.{0,50}(until 15 Dec\|this week\|before 16 Dec)\|(worker\|harness).{0,30}deepseek.{0,50}(until 15 Dec\|this week\|before 16 Dec)` | 2026-12-10 | Before 16 Dec no DeepSeek worker/harness runs (free Ember week, 9-10 Dec); DeepSeek wording is ladder-from-16-Dec text, not this week's pick | `tasks/RULINGS.md` (Models and keys) | * |
| `paid OpenCode model unless\|paid.*unless both Ember lanes are exhausted\|no paid OpenCode model unless` | 2026-12-10 | The paid-reader escape clause was removed 10 Dec: never a paid model (nor another free model for readers/graders/vision) without asking Shivam | `tasks/RULINGS.md` (Models and keys) | * |
| `Meta \(Muse Code\)(?:(?!Go).){0,30}-> OpenCode Zen\|Zen, then OpenCode Go\|Zen -> Go\|Zen before Go\|Meta -> Zen` | 2026-12-10 | Lane order changed 10 Dec: Go before Zen in both orders (Zen's free tier capped out twice on 10 Dec, Go never) | `reality_engine/scripts/harness_quota.py` (`TASK_CHAIN`, `EMBER_CHAIN`) | * |
| `Colab first, Ember once units run out\|Ember (?:only )?(?:once|when) (?:Colab )?units run out` | 2026-12-10 | Shivam 10 Dec ~18:50 IST: Muse Ember 1.1 is the main AR reader; the A100 was always supplementary, so reading never waits for Colab GPUs | `tasks/RULINGS.md` (Models and keys) | * |
| `Meta>Go>Zen\|Go>Zen>Meta\|then OpenCode Zen\|Go, then Zen` | 2026-12-10 | Shivam 10 Dec ~22:45 IST: never OpenCode Zen; the same free Ember runs on OpenCode Go | `reality_engine/scripts/harness_quota.py` (`TASK_CHAIN`, `EMBER_CHAIN`) | * |
| `Answer runs:\s*Excel\+CSV\|answer_run_report\.py.{0,60}(Excel\|CSV)\|paired Excel \(\.xlsx\) and CSV` | 2026-12-11 | Shivam 11 Dec 2026: the table was a fix for bloated verbose outputs; he no longer opens CSV files. Replaced by HTML/Excel reports (R-0084) and the Drive control room (R-0088). | tasks/RULINGS.md (Replies/reports line: R-0084, R-0088) | * |
| `All-Peers Ensemble \(FF5 is one peer, not the trunk\)\|Every perspective that explains even a tiny movement competes for weighting` | 2026-12-11 | Shivam 11 Dec 2026: a baseline strategy must be found first; ensembles come after (agrees with FRAMEWORK and R-0089). Re-proposal allowed once a baseline beats the benchmark. | tasks/FRAMEWORK.md; docs/rulings/rules.jsonl R-0089 | * |
| `Strict Solvency Gate \(Secondary\)\|Secondary solvency gate before thesis synthesis\|promoter pledge >\s*15% OR interest_coverage <\s*2\.5` | 2026-12-11 | Shivam 11 Dec 2026: a general guideline, not a standing rule; not needed. Origin of the 15% / 2.5x / 1.5x cutoffs was never logged (DECISION_LOG:897). | docs/rulings/rules.jsonl R-0008 (heuristics are guides with justified exceptions) | * |
