# foreman_dispatch.py — dispatch queue for the dumb Ember relay (T-318, 11 Dec 2026)

Code: `reality_engine/scripts/foreman_dispatch.py` (stdlib only).
Tests: `reality_engine/tests/test_foreman_dispatch.py`.

## Why

A Python script cannot call T3's `delegate_task` tool. So the script makes
every decision — brief text, model, retry count, delegation depth — and
writes it into a dispatch file. A stateless Ember relay thread then only
copies the exact fields from `next` into `delegate_task` and exits. The
relay has zero design authority: it cannot invent briefs, choose models, or
loop retries on its own (Neon's caveat when this design was reviewed). All
judgement lives in this script, where it is testable and capped.

```
enqueue (brief file + rules block, caps checked)
  -> queue/<id>.json
  -> relay thread: next -> delegate_task (copy verbatim) -> mark-sent
  -> worker runs
  -> mark-done (verdict in done/<id>.json)
     or mark-failed: attempts left -> back to queue/ at attempt+1
                     attempts spent -> failed/<id>.json + tripwire alert
```

## Usage

```powershell
python -m reality_engine.scripts.foreman_dispatch enqueue --id <id> --title "<title>" --brief-file <path> [--tags a,b] [--role worker] [--model muse-ember-1.1] [--provider muse] [--effort max] [--isolation worktree|shared] [--parent <id>] [--attempt 1] [--max-attempts 2] [--rules-store <path>]
python -m reality_engine.scripts.foreman_dispatch next
python -m reality_engine.scripts.foreman_dispatch mark-sent --id <id> --task-id <t3 task id>
python -m reality_engine.scripts.foreman_dispatch mark-done --id <id> --verdict MATCH|DRIFT|BREAK|PASS|FAIL [--note "<note>"]
python -m reality_engine.scripts.foreman_dispatch mark-failed --id <id> --reason "<reason>"
python -m reality_engine.scripts.foreman_dispatch relay-prompt
```

Defaults: `--role worker`, `--model muse-ember-1.1`, `--provider muse`,
`--effort max`, `--isolation worktree`, `--attempt 1`, `--max-attempts 2`.
Every command except `next`/`relay-prompt` prints one JSON summary line.
Refusals exit 2 with the reason on stderr and write nothing.

`relay-prompt` prints the fixed prompt the relay thread runs with: run
`next`; if empty reply EMPTY and stop; otherwise call `delegate_task` with
exactly title, task, target, isolation, role from that JSON (change
nothing), run `mark-sent` with the returned task id, reply the id, and stop.

## Layout and file contract

Dispatch root: `$FOREMAN_ROOT`, else `D:/RealityEngine/dispatch/` (or
`C:/RealityEngine_D/dispatch/` when `D:/` is absent). Four state dirs:

| Dir | Holds |
|---|---|
| `queue/` | Waiting for the relay; `next` reads oldest first (FIFO by `created_utc`) |
| `sent/` | Dispatched; file gained `task_id` + `sent_utc` |
| `done/` | Finished; file gained `verdict`, optional `note`, `done_utc` |
| `failed/` | Attempts exhausted; file gained `failure_reason`, `failed_utc`, `failures[]` |

Moves write the destination atomically (temp file + fsync + `os.replace`),
then remove the source. `done/` and `failed/` are terminal: further
mark commands on them refuse, so a terminal failure alerts exactly once.

`queue/<id>.json` fields: `id`, `title`, `task` (final brief, below),
`target` (`providerInstanceId`, `model`, `options` — `{"effort": ...}`),
`isolation`, `role`, `depth`, `attempt`, `max_attempts`, `parent` (id or
null), `created_utc`, `rules_ids` (the `R-…` ids in the Rules block).

`next` prints exactly what the relay sends — `id`, `title`, `task`,
`target`, `isolation`, `role` — or `{"empty": true}` when the queue is empty.

## The brief and the Rules block

The final `task` is: brief text + `\n\nRules:\n` + the output of
`python -m reality_engine.scripts.rules_for --task <brief> --tags … --role …`
+ a footer naming the dispatch id. (`rules_for` output itself starts with
its own `Rules:` header, and a DRAFT warning while the draft store is in
use, so the nested header is expected.) Every provider therefore receives
the standing rules with their reasons, core hard limits first. The store
can be pointed elsewhere with `--rules-store` or `$FOREMAN_RULES_STORE`.

## Caps (all enforced in `enqueue`, before anything is written)

- **Depth ≤ 2.** Top level is 1; a child is parent depth + 1. Depth 3 is
  refused. Parent must exist in some state dir.
- **Attempts ≤ 2, hard cap.** `--max-attempts` above 2 refuses; `--attempt`
  must be within `1..max_attempts`.
- **OpenCode Zen banned.** Any model or provider id starting `opencode/`
  refuses (`opencode-go/…` is a different lane and stays allowed).
- **Empty brief refused** (missing file or whitespace only), as are empty
  titles, malformed ids, and ids already active in `queue/` or `sent/`.

## Failures and the tripwire

`mark-failed` on attempt < max re-enqueues the same dispatch at
attempt + 1 (sent markers cleared, failure recorded in `failures[]`); the
relay never retries by itself. A manual re-enqueue of a `failed/` id is
the same retry by hand: it must carry `--attempt` = old attempt + 1.
On the final failure the dispatch moves to `failed/` and one escalation
row is appended to `<dispatch root>/../watch/alerts.jsonl` (the same file
`tree_watch.py` writes; override with `$FOREMAN_ALERTS_FILE`):
`{utc, kind: "tripwire", severity: "high", id, title, attempt,
max_attempts, reason, detail}`. Two failures on one dispatch therefore
wake the Neon architect instead of looping. `mark-done` verdicts
(MATCH/DRIFT/BREAK/PASS/FAIL) are recorded in the `done/` file for the
architect's review; this script itself only tripwires on exhausted
failures.

## Tests

```powershell
$env:REALITY_DATA_ROOT = "<empty temp dir>"
python -m pytest reality_engine/tests/test_foreman_dispatch.py -q
```

Tests use a tmp_path dispatch root (`$FOREMAN_ROOT`) and a fake rules
store (`$FOREMAN_RULES_STORE`): Rules block included, depth 3 refused,
attempt cap, Zen refused, FIFO `next`, mark-* moves, second failure
writes the tripwire alert.
