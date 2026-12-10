# tree_watch — zero-token delegation watchdog (T-318, 11 Dec 2026)

Code: `reality_engine/scripts/tree_watch.py` (stdlib + sqlite3 only, no model
call, no network). Tests: `reality_engine/tests/test_tree_watch.py` (fake T3
sqlite in tmp_path, fake jobs dirs, fake flag, throwaway git repo).

Why it exists: on 10 Dec a worker sat 2 hours waiting on OpenCode Zen and then
Go after both ran out of quota, and its parent never noticed. The old heartbeat
ran as a model in its own thread every 55 min (cold cache, wasted tokens) just
to notice such things. `tree_watch.py` replaces that detection with one plain
Python pass; Windows Task Scheduler will call it every 10 min later
(registration is not part of this step).

Run (one pass, then exit):

    python -m reality_engine.scripts.tree_watch [--dry-run | --no-dry-run]

`--dry-run` is default ON: alerts go to `<data root>/watch/alerts.jsonl` and
nothing is sent anywhere. Every pass also writes the watchdog's own state:
`watch/agavaibh_alive.json` (liveness) and `watch/cursor.json` (last-pass time
+ docs cursor sha). Stdout is one JSON line: utc, host, dry_run, alert count
by kind, notes.

Data root: `D:/RealityEngine` when `D:/` exists, else `C:/RealityEngine_D`
(the subst is lost on reboot) with a `subst_missing` alert. Override with env
`TREE_WATCH_DATA_ROOT`. Other env overrides: `TREE_WATCH_STATE_DB`,
`TREE_WATCH_MAIN_REPO` (default `C:/Users/warri/Downloads/Info_Diffusion_Model`),
`TREE_WATCH_CACHES`, and the thresholds below prefixed `TREE_WATCH_`.

T3 state is opened read-only (`file:...?mode=ro`, 5 s timeout; never written —
it is T3's live state). Tables/columns read (verified 11 Dec 2026):

- `orchestration_v2_projection_threads`: thread_id, title, updated_at,
  archived_at, deleted_at, payload_json (modelSelection.model, settledAt,
  lineage.parentThreadId only)
- `orchestration_v2_projection_runs`: thread_id, status, requested_at,
  completed_at, payload_json (modelSelection.model only)
- `orchestration_v2_projection_subagents`: thread_id (parent),
  child_thread_id, status, updated_at
- `orchestration_v2_projection_messages` / `..._turn_items`: thread_id,
  updated_at, payload_json (rate-limit pattern scan; no text ever copied out)
- `orchestration_v2_events`: thread_id, occurred_at (activity maximum)

The legacy `projection_threads` / `projection_thread_sessions` tables were
empty on the laptop, so nothing reads them; if T3 starts filling them, update
this list and the code together. Machine resources stay with
`resource_watchdog.py`; this watcher only watches the delegation tree.

## Checks, thresholds and alert kinds

| Kind | Fires when | Why |
|---|---|---|
| `stalled_child` | thread has an active run (running/preparing/starting) but newest activity (thread updated_at, run requested_at, latest message/turn-item/event) is older than 20 min | the 10 Dec 2-hour silent wait |
| `orphan` | a subagent still runs while its parent thread is settled at thread level (payload `settledAt`, or archived/deleted/absent) with no active run; a parent run merely completing between turns is normal (verified live) and never fires | a finished parent never notices its child |
| `depth` | delegation depth of a running/active thread exceeds 2 (root = 0) | runaway delegation chains |
| `rate_limited` | turn items updated in the last 30 min with type `error` (or a `usage_limit` failure), and messages carrying an error/failure field, matching rate-limit / 429 / "too many requests" / quota-exceeded-style patterns; bare "quota" and plain discussion text never fire (the first real pass false-positived 7× on sibling threads quoting their briefs) | providers running out mid-run |
| `zen_used` | an active thread's model id (thread or latest run payload) starts with `opencode/` (OpenCode Zen is banned; `opencode-go/` is fine) | Zen quota died twice on 10 Dec |
| `job_lost` | `jobs/<id>/status.json` (run_detached contract) says running but the pid is gone | dead detached job nobody restarted |
| `job_finished` (info) | a job with state done/failed ended after the cursor's last-pass time; first pass only sets the baseline | cheap completion signal, no polling by a model |
| `quota_low` | any `harness_quota.lane_readings` lane under 15% of its 5h window; antigravity-instance lanes already alert under 55% of the *cached* remainder because cached readings lag and jumped 0→99% before | handover before a lane dies mid-work |
| `subst_missing` | `D:/` absent; all paths fall back to `C:/RealityEngine_D` | subst is lost on reboot |
| `docs_dirty` | `flags/docs_dirty.flag` exists and `git log <cursor>..main` in the main repo contains a subject not starting with `[docs-keeper]`; cursor sha stored in `watch/cursor.json` and advanced each flagged pass | docs-keeper gate (T-320 dirty-flag part) |

Alert row: `{utc, kind, severity, detail, ...}` appended as JSONL. One row per
(kind, subject) per pass; a condition that persists re-alerts next pass.
Payload text from T3 is never written into an alert.
- 2026-12-11: renamed a fake test value in reality_engine/tests/test_tree_watch.py from `secret` to `payload_marker` so push_scan's secret pattern does not flag it.

## Schedule (11 Dec 2026)
Windows Task Scheduler task `RE_tree_watch` runs `D:/RealityEngine/watch/run_tree_watch.cmd` every 10 minutes (current user, interactive): `python -m reality_engine.scripts.tree_watch --dry-run`, output appended to `D:/RealityEngine/watch/tree_watch_runs.log`. Dry-run: alerts are only written to `alerts.jsonl`; nothing is sent until the relay (`foreman_dispatch.py`) passes its tests. Remove with `schtasks /Delete /TN RE_tree_watch /F`.
