---
name: worker-brief-merge
description: Brief a code worker (T3 delegate_task; model per `tasks/RULINGS.md` Models and keys) prescriptively, then review and merge its branch with docs, tests and the review log. Use whenever handing code work to a worker or when a delegated task reports back.
---

# Brief -> review -> merge

## Choose the worker
**Current worker model: `tasks/RULINGS.md` (Models and keys); lane order: `harness_quota` `task_chain` in
`reality_engine/scripts/harness_quota.py`. No other model without asking Shivam while RULINGS says so. The ladder below applies again when RULINGS says so.**

Start every worker with T3 Code's `delegate_task` (Shivam 5 Dec 2026; dsh, agy-worker and gemini-worker are retired), with
`isolation: "worktree"` for code. DeepSeek (`opencode`, `opencode-go/deepseek-v4-pro`) off-peak only (peak Mon-Fri
06:30-09:30, 11:30-15:30 IST); Hydrogen (`antigravity`, `gemini-4-hydrogen`) any hour, each job to whoever does it
better; errands on a free `opencode-go/...` model (skill `model-ladder`); max 4 code workers; read-only for audits,
and the brief says so.

## Brief template (scout first: Opus finds the rows, file:line and a fast check)
```
Goal: <one line>. T-<ticket>.
Evidence: <rows / file:line / counts / report path to read first>
Steps: 1..n (numbered, each checkable)
Files: <only these>
Accept: <test_cmd passes> + <measured check, e.g. fingerprint unchanged>
Stop if: <condition>: report and stop.            (e.g. a rule changes > 3% of verified rows)
Pitfalls: run tests with PYTEST, not unittest (unittest skips pytest functions; fix 3 shipped a break that way);
  never write under C:/RealityEngine or D:/RealityEngine; regexes via the file editor; no model calls.
Budget: <minutes>.  Ticket: T-<n>
```
`test_cmd`: `python -m pytest -q <files>` — per file, not the whole suite (RAM).

## Review
Read the delegated task's final report (it arrives as a notification; never poll it), then the diff of its branch. Run the tests yourself, then your own sample on real data (the worker's self-check overstates). Fix small defects yourself in the worktree and say so in the review row.

## Merge (main checkout)
```
git merge --no-ff --no-commit <branch>; git rm -q --cached PROGRESS_NOTES.md; rm -f PROGRESS_NOTES.md
python -m pytest -q <files>
```
Append a `tasks/efficiency/worker_reviews.jsonl` row (id, ticket, stage, reviewer, verdict, evidence, lesson), add or update the STATE line (STATE <= 4,000 chars), docs updated in the same merge (no docs, no merge), and a commit message naming the ticket.
Then `git worktree remove --force <wt>`, `git branch -D <branch>`. (Wolf and Eagle, the two dsh-era managers, are gone since 5 Dec: one Claude session in T3 reviews.)
