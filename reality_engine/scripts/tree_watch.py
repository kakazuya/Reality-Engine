"""Zero-token tree watchdog: one pass, alerts only (T-318, Shivam 11 Dec 2026).

Replaces the 55-minute model heartbeat for *detection*: the old heartbeat ran
as a model in its own thread every 55 min (cold cache, wasted tokens) and sat
2 hours unnoticed on 10 Dec while a worker waited on two exhausted providers.
This script is plain Python (stdlib + sqlite3, no model call, no network).
Windows Task Scheduler will call it every 10 min later; registering that
schedule is a separate step and is NOT done here.

One run = one check pass. Output: alert rows appended to
``<data root>/watch/alerts.jsonl`` plus a one-line JSON summary on stdout.
``--dry-run`` is the default ON for now: alerts are written to the file and
nothing is sent anywhere (no network, no Telegram, no process control).

Checks and alert kinds (see ``docs/ops/tree_watch.md`` for why each exists):
  stalled_child  thread has an active run but no activity for > STALL_MINUTES
  orphan         a subagent still runs while its parent thread has settled
  depth          delegation depth > MAX_DEPTH
  rate_limited   recent turn items/messages mention a provider rate limit
  zen_used       a model id starts with ``opencode/`` (OpenCode Zen is banned)
  job_lost       a run_detached job says running but its pid is gone
  job_finished   a run_detached job ended since the last pass (info)
  quota_low      a lane under 15% of its 5h window (antigravity: under 55%
                 of the *cached* remainder, because those readings lag)
  subst_missing  ``D:/`` is gone (subst lost after reboot); ``C:/RealityEngine_D``
                 is used for every path instead
  docs_dirty     ``flags/docs_dirty.flag`` exists and a non-``[docs-keeper]``
                 commit landed on ``main`` since the stored cursor

T3 state (``~/.t3/userdata/statev2.sqlite``) is opened READ-ONLY
(``file:...?mode=ro``, short timeout) and only the columns listed in
``docs/ops/tree_watch.md`` are read. Payloads are parsed only for the model
id, settled flag and lineage; message/item payload text is scanned only for
rate-limit patterns and no snippet is ever written to an alert (the file may
hold secrets). This script never writes any T3 file. Machine resources are
``resource_watchdog.py``'s job; this file only watches the delegation tree,
providers, detached jobs, quota, the subst drive and the docs gate.

Usage:
    python -m reality_engine.scripts.tree_watch [--dry-run | --no-dry-run]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import socket
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Callable

# ---- Config (top of file; every path overridable by env, for tests) ----------

def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw) if raw else default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


# Data root holding watch/, jobs/ and flags/. D:/ is normally a subst of
# C:/RealityEngine_D (see resolve_data_root).
D_DATA_ROOT = Path("D:/RealityEngine")
C_DATA_ROOT = Path("C:/RealityEngine_D")
DATA_ROOT_ENV = "TREE_WATCH_DATA_ROOT"
STATE_DB = _env_path("TREE_WATCH_STATE_DB", Path.home() / ".t3" / "userdata" / "statev2.sqlite")
MAIN_REPO = _env_path("TREE_WATCH_MAIN_REPO", Path("C:/Users/warri/Downloads/Info_Diffusion_Model"))
CACHES = _env_path("TREE_WATCH_CACHES", Path.home() / ".t3" / "caches")

STALL_MINUTES = _env_float("TREE_WATCH_STALL_MINUTES", 20.0)
RATE_LIMIT_WINDOW_MINUTES = _env_float("TREE_WATCH_RATE_LIMIT_WINDOW_MINUTES", 30.0)
MAX_DEPTH = _env_int("TREE_WATCH_MAX_DEPTH", 2)
QUOTA_LOW_PCT = _env_float("TREE_WATCH_QUOTA_LOW_PCT", 15.0)
ANTIGRAVITY_CACHED_REMAINING_PCT = _env_float("TREE_WATCH_ANTIGRAVITY_CACHED_REMAINING_PCT", 55.0)
DB_TIMEOUT_SEC = _env_float("TREE_WATCH_DB_TIMEOUT_SEC", 5.0)

ACTIVE_RUN_STATUSES = {"running", "preparing", "starting"}
TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled", "canceled", "interrupted", "error", "rolled_back"}
FINISHED_JOB_STATES = {"done", "failed"}

# Provider-limit text patterns (matched against lowercased payload text; the
# matched snippet is never copied into an alert). Bare "quota" is not enough:
# threads legitimately discuss quota policy, so quota must sit next to an
# exceeded/exhausted/insufficient/limit wording.
RATE_LIMIT_PATTERNS = [
    re.compile(r"rate[-\s]?limit"),
    re.compile(r"\b429\b"),
    re.compile(r"too many requests"),
    re.compile(r"quota[^.]{0,40}(exceeded|exhausted|insufficient|limit)"),
    re.compile(r"(exceeded|exhausted|insufficient)[^.]{0,40}quota"),
    re.compile(r"usage_limit"),
]

SQLITE_LIMIT = 20000


def parse_time(text: Any) -> dt.datetime | None:
    """ISO time to aware UTC. T3 stores Z-suffixed UTC; a naive time reads as UTC."""
    if not text:
        return None
    try:
        t = dt.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.astimezone(dt.timezone.utc)


def iso_z(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def pid_alive(pid: Any) -> bool:
    """True when ``pid`` names a live process. Stdlib only; never raises."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except (OSError, OverflowError):
        return False
    return True


def resolve_data_root(explicit: Path | None = None,
                      d_exists: Callable[[], bool] | None = None,
                      fallback: Path | None = None) -> tuple[Path, bool]:
    """(root, subst_missing). An explicit path (param or env) wins outright;
    otherwise D:/RealityEngine, or the C: fallback when D:/ is gone."""
    raw = explicit or (Path(os.environ[DATA_ROOT_ENV]) if os.environ.get(DATA_ROOT_ENV) else None)
    if raw:
        return raw, False
    exists = d_exists or (lambda: Path("D:/").exists())
    if exists():
        return D_DATA_ROOT, False
    return fallback or C_DATA_ROOT, True


class Alerts:
    """Collects alert rows for one pass; one row per (kind, subject)."""

    def __init__(self, now: dt.datetime):
        self.now = now
        self.rows: list[dict[str, Any]] = []
        self._seen: set[tuple[str, str]] = set()

    def add(self, kind: str, subject: str, detail: str, severity: str = "warn", **extra: Any) -> bool:
        key = (kind, subject)
        if key in self._seen:
            return False
        self._seen.add(key)
        row: dict[str, Any] = {"utc": iso_z(self.now), "kind": kind, "severity": severity,
                               "detail": detail, **extra}
        self.rows.append(row)
        return True

    def by_kind(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.rows:
            out[r["kind"]] = out.get(r["kind"], 0) + 1
        return out


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def _payload_model(payload: Any) -> str:
    """Model id from a T3 payload_json (modelSelection.model), else ''."""
    try:
        obj = json.loads(payload or "{}")
    except ValueError:
        return ""
    sel = obj.get("modelSelection") if isinstance(obj, dict) else None
    if isinstance(sel, dict) and sel.get("model"):
        return str(sel["model"])
    if isinstance(sel, str):
        return sel
    return str(obj.get("model") or "") if isinstance(obj, dict) else ""


def _payload_obj(payload: Any) -> dict[str, Any]:
    try:
        obj = json.loads(payload or "{}")
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def _ro_connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=DB_TIMEOUT_SEC)


def _latest_activity(con: sqlite3.Connection, thread_id: str, candidates: list[Any]) -> dt.datetime | None:
    """Newest activity time for a thread: given candidates plus bounded
    per-thread maxima from messages and turn items (indexed by thread_id)."""
    best: dt.datetime | None = None
    for raw in candidates:
        t = parse_time(raw)
        if t is not None and (best is None or t > best):
            best = t
    for sql in (
        "SELECT max(updated_at) FROM orchestration_v2_projection_messages WHERE thread_id = ?",
        "SELECT max(updated_at) FROM orchestration_v2_projection_turn_items WHERE thread_id = ?",
        "SELECT max(occurred_at) FROM orchestration_v2_events WHERE thread_id = ?",
    ):
        try:
            row = con.execute(sql, (thread_id,)).fetchone()
        except sqlite3.Error:
            continue
        t = parse_time(row[0]) if row else None
        if t is not None and (best is None or t > best):
            best = t
    return best


def check_threads(db_path: Path, now: dt.datetime, alerts: Alerts, notes: list[str]) -> None:
    """Checks 1-2: stalled_child, orphan, depth, rate_limited, zen_used."""
    if not db_path.exists():
        notes.append(f"T3 state not found, thread checks skipped: {db_path}")
        return
    try:
        con = _ro_connect(db_path)
    except sqlite3.Error:
        notes.append("T3 state unreadable (thread checks skipped).")
        return
    try:
        threads: dict[str, dict[str, Any]] = {}
        for tid, title, updated, archived, deleted, payload in con.execute(
                "SELECT thread_id, title, updated_at, archived_at, deleted_at, payload_json "
                "FROM orchestration_v2_projection_threads ORDER BY updated_at DESC LIMIT ?",
                (SQLITE_LIMIT,)):
            if deleted or archived:
                continue
            obj = _payload_obj(payload)
            lineage = obj.get("lineage") if isinstance(obj.get("lineage"), dict) else {}
            threads[tid] = {"title": title or "", "updated_at": updated,
                            "model": _payload_model(payload),
                            "settled": bool(obj.get("settledAt")),
                            "parent": str(lineage.get("parentThreadId") or "")}
        # Latest + active run per thread (rows come newest-requested first per ordinal
        # ordering by requested_at, so the first row seen per thread is its latest).
        latest_run: dict[str, dict[str, Any]] = {}
        active_threads: set[str] = set()
        run_rows = con.execute(
            "SELECT thread_id, status, requested_at, completed_at, payload_json "
            "FROM orchestration_v2_projection_runs ORDER BY requested_at DESC LIMIT ?",
            (SQLITE_LIMIT,)).fetchall()
        for tid, status, requested, completed, payload in run_rows:
            st = str(status or "").lower()
            if tid not in latest_run:
                latest_run[tid] = {"status": st, "requested_at": requested,
                                   "completed_at": completed, "model": _payload_model(payload)}
            if st in ACTIVE_RUN_STATUSES:
                active_threads.add(tid)
        subagents = con.execute(
            "SELECT thread_id, child_thread_id, status, updated_at "
            "FROM orchestration_v2_projection_subagents ORDER BY updated_at DESC LIMIT ?",
            (SQLITE_LIMIT,)).fetchall()
    except sqlite3.Error:
        notes.append("T3 state unreadable (thread checks skipped).")
        con.close()
        return
    try:
        _thread_alerts(con, threads, latest_run, active_threads, subagents, now, alerts)
        _rate_limit_alerts(con, now, alerts)
    finally:
        con.close()


def _thread_alerts(con: sqlite3.Connection, threads: dict[str, dict[str, Any]],
                   latest_run: dict[str, dict[str, Any]], active_threads: set[str],
                   subagents: list[tuple], now: dt.datetime, alerts: Alerts) -> None:
    # -- stalled_child + zen_used (per active thread) -------------------------
    for tid in sorted(active_threads):
        info = threads.get(tid, {})
        run = latest_run.get(tid, {})
        last = _latest_activity(con, tid, [info.get("updated_at"), run.get("requested_at")])
        if last is not None and (now - last).total_seconds() > STALL_MINUTES * 60:
            idle_min = round((now - last).total_seconds() / 60, 1)
            alerts.add("stalled_child", tid,
                       f"thread active but idle {idle_min:g} min (limit {STALL_MINUTES:g}); "
                       f"title={info.get('title', '')!r} last_activity={iso_z(last)}",
                       thread_id=tid, title=info.get("title", ""),
                       last_activity_utc=iso_z(last), idle_minutes=idle_min)
        for model in {info.get("model", ""), run.get("model", "")}:
            if model.startswith("opencode/"):
                alerts.add("zen_used", f"{tid}|{model}",
                           f"OpenCode Zen model in use: {model} (Zen is banned)",
                           thread_id=tid, model=model)
    # -- parent map (subagents first, lineage as fallback) for orphan + depth -
    parent_of: dict[str, str] = {}
    for parent, child, _status, _upd in subagents:
        if child:
            parent_of[str(child)] = str(parent)
    for tid, info in threads.items():
        if info.get("parent"):
            parent_of.setdefault(tid, info["parent"])

    def parent_settled(parent: str) -> bool:
        # Thread-level settled only. A parent run completing is normal between
        # turns (verified live 11 Dec: the orchestrator parent completed runs
        # every few minutes with settledAt=None while its children ran) and
        # must not orphan-alert. Archived/deleted parents never reach the
        # threads dict, so absence there also counts as settled.
        if parent in active_threads:
            return False
        info = threads.get(parent)
        return info is None or bool(info.get("settled"))

    # -- orphan ----------------------------------------------------------------
    for parent, child, status, _upd in subagents:
        if str(status or "").lower() != "running" or not child:
            continue
        if parent_settled(str(parent)):
            alerts.add("orphan", str(child),
                       f"child still running but parent thread settled/finished: parent={parent}",
                       thread_id=str(child), parent_thread_id=str(parent),
                       parent_title=threads.get(str(parent), {}).get("title", ""),
                       child_title=threads.get(str(child), {}).get("title", ""))
    # -- depth ------------------------------------------------------------------
    def depth_of(tid: str, seen: frozenset) -> int:
        parent = parent_of.get(tid, "")
        if not parent or parent in seen:
            return 0
        return 1 + depth_of(parent, seen | {tid})

    running_children = {str(c) for _p, c, s, _u in subagents if str(s or "").lower() == "running" and c}
    for child in sorted(running_children | active_threads):
        d = depth_of(child, frozenset())
        if d > MAX_DEPTH:
            alerts.add("depth", child,
                       f"delegation depth {d} exceeds limit {MAX_DEPTH}",
                       thread_id=child, depth=d,
                       title=threads.get(child, {}).get("title", ""))


def _rate_limit_alerts(con: sqlite3.Connection, now: dt.datetime, alerts: Alerts) -> None:
    """Recent (last RATE_LIMIT_WINDOW_MINUTES) error-context payloads matching
    provider-limit patterns. Only thread id + kind are reported, never payload
    text. Error context is required: the first real pass false-positived on
    sibling threads merely quoting the word "rate limit" from their briefs, so
    plain discussion text (assistant/reasoning items) never alerts — only
    type='error' items, usage_limit failures, or payloads carrying an
    error/failure field do."""
    cutoff = iso_z(now - dt.timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES))

    def hits(payload: Any) -> bool:
        text = str(payload or "").lower()
        return any(p.search(text) for p in RATE_LIMIT_PATTERNS)

    try:
        items = con.execute(
            "SELECT thread_id, type, payload_json FROM orchestration_v2_projection_turn_items "
            "WHERE updated_at >= ? ORDER BY updated_at DESC LIMIT 500", (cutoff,)).fetchall()
    except sqlite3.Error:
        items = []
    for tid, itype, payload in items:
        # type='error' only: a sibling writing quota code puts the literal text
        # "usage_limit" into file_change/command payloads (seen in the first
        # real passes), which must not alert. The usage_limit pattern is
        # already in RATE_LIMIT_PATTERNS, so one condition covers it.
        if str(itype or "").lower() == "error" and hits(payload):
            alerts.add("rate_limited", f"{tid}|turn_item",
                       f"provider rate-limit/quota error item in last "
                       f"{RATE_LIMIT_WINDOW_MINUTES:g} min",
                       thread_id=str(tid), source="turn_item")
    try:
        messages = con.execute(
            "SELECT thread_id, payload_json FROM orchestration_v2_projection_messages "
            "WHERE updated_at >= ? ORDER BY updated_at DESC LIMIT 500", (cutoff,)).fetchall()
    except sqlite3.Error:
        messages = []
    for tid, payload in messages:
        # Only a top-level error/failure field counts. Message payloads are
        # mostly {text, ...}; the word "error" inside quoted discussion text
        # false-positived in the first real passes.
        obj = _payload_obj(payload)
        subtree = json.dumps({k: obj[k] for k in ("error", "failure") if k in obj}).lower()
        if subtree and any(p.search(subtree) for p in RATE_LIMIT_PATTERNS):
            alerts.add("rate_limited", f"{tid}|message",
                       f"provider rate-limit/quota error in recent message "
                       f"(last {RATE_LIMIT_WINDOW_MINUTES:g} min)",
                       thread_id=str(tid), source="message")


def check_jobs(jobs_dir: Path, cursor: dict[str, Any], now: dt.datetime,
               alive: Callable[[Any], bool], alerts: Alerts, notes: list[str]) -> None:
    """Check 3: run_detached jobs under ``<root>/jobs/<id>/status.json``."""
    if not jobs_dir.is_dir():
        notes.append(f"jobs dir not found, job checks skipped: {jobs_dir}")
        return
    last_pass = parse_time(cursor.get("last_pass_utc"))
    for status_path in sorted(jobs_dir.glob("*/status.json")):
        job = _read_json(status_path)
        if job is None:
            notes.append(f"unreadable job status skipped: {status_path}")
            continue
        job_id = str(job.get("job_id") or status_path.parent.name)
        state = str(job.get("state") or "").lower()
        if state == "running":
            if not alive(job.get("pid")):
                alerts.add("job_lost", job_id,
                           f"job state=running but pid {job.get('pid')} is gone",
                           job_id=job_id, pid=job.get("pid"), cmd=str(job.get("cmd") or "")[:200])
        elif state in FINISHED_JOB_STATES and last_pass is not None:
            ended = parse_time(job.get("ended_utc"))
            if ended is not None and ended > last_pass:
                alerts.add("job_finished", job_id,
                           f"job {state} (exit_code={job.get('exit_code')}) since last pass",
                           severity="info", job_id=job_id, state=state,
                           exit_code=job.get("exit_code"), ended_utc=iso_z(ended))


def check_quota(caches: Path, now: dt.datetime, alerts: Alerts, notes: list[str]) -> None:
    """Check 4: quota lanes via harness_quota.lane_readings (cached readings)."""
    try:
        from reality_engine.scripts.harness_quota import lane_readings
        lanes = lane_readings(caches, now)
    except Exception:
        notes.append("quota readings unavailable (harness_quota.lane_readings failed).")
        return
    for lane in lanes:
        try:
            five_left = 100.0 - float(lane.get("five_used"))
        except (TypeError, ValueError):
            continue
        name = str(lane.get("lane") or lane.get("instanceId") or "?")
        if five_left < QUOTA_LOW_PCT:
            alerts.add("quota_low", name,
                       f"lane {name} has {five_left:.1f}% of its 5h window left "
                       f"(limit {QUOTA_LOW_PCT:g}%)",
                       lane=name, five_left=round(five_left, 1))
        elif str(lane.get("instanceId") or "").startswith("antigravity") \
                and five_left < ANTIGRAVITY_CACHED_REMAINING_PCT:
            alerts.add("quota_low", name,
                       f"antigravity lane {name} cached 5h remaining {five_left:.1f}% is under "
                       f"{ANTIGRAVITY_CACHED_REMAINING_PCT:g}% (cached readings lag and can jump)",
                       lane=name, five_left=round(five_left, 1), cached=True)


def _git_log_subjects(repo: Path, cursor_sha: str | None) -> tuple[list[tuple[str, str]] | None, str | None]:
    """(commits, head_sha); commits are (sha, subject) for cursor..main, newest last.
    Returns (None, error) on any git failure."""
    def run(*args: str) -> str:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                              text=True, timeout=15)
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "git failed").strip()[:200])
        return proc.stdout

    try:
        head = run("rev-parse", "main").strip()
        if not cursor_sha:
            return [], head
        out = run("log", f"{cursor_sha}..main", "--format=%H%x09%s")
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
        return None, str(exc)
    commits = []
    for line in out.splitlines():
        sha, _, subject = line.partition("\t")
        if sha.strip():
            commits.append((sha.strip(), subject))
    return commits, head


def check_docs(root: Path, main_repo: Path, cursor: dict[str, Any],
               alerts: Alerts, notes: list[str]) -> str | None:
    """Check 6: docs keeper gate. Returns the new docs cursor sha (or None to keep)."""
    flag = root / "flags" / "docs_dirty.flag"
    if not flag.exists():
        return None
    cursor_sha = str(cursor.get("docs_cursor_sha") or "") or None
    commits, err_or_head = _git_log_subjects(main_repo, cursor_sha)
    if commits is None:
        notes.append(f"docs gate git check failed ({err_or_head}).")
        return None
    head = err_or_head or ""
    offenders = [(sha, subj) for sha, subj in commits if not subj.startswith("[docs-keeper]")]
    if offenders:
        listing = "; ".join(f"{sha[:7]} {subj}" for sha, subj in offenders[:5])
        alerts.add("docs_dirty", "docs",
                   f"{len(offenders)} non-[docs-keeper] commit(s) on main since cursor: {listing}",
                   commits=len(offenders),
                   first_sha=offenders[0][0], first_subject=offenders[0][1])
    return head or None


def run_pass(*, now: dt.datetime | None = None, data_root: Path | None = None,
             state_db: Path | None = None, main_repo: Path | None = None,
             caches: Path | None = None, alive: Callable[[Any], bool] | None = None,
             d_exists: Callable[[], bool] | None = None, fallback_root: Path | None = None,
             dry_run: bool = True) -> dict[str, Any]:
    """One check pass. Writes alerts.jsonl, the liveness file and the cursor
    under ``<root>/watch/`` (the watchdog's own state, in both modes); sends
    nothing anywhere. Returns the one-line summary dict."""
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    root, subst_missing = resolve_data_root(data_root, d_exists, fallback_root)
    watch_dir = root / "watch"
    watch_dir.mkdir(parents=True, exist_ok=True)
    cursor_path = watch_dir / "cursor.json"
    cursor = _read_json(cursor_path) or {}
    alerts = Alerts(now)
    notes: list[str] = []

    if subst_missing:
        alerts.add("subst_missing", "D:",
                   f"D:/ missing (subst lost?); using {root} for all paths",
                   severity="warn", data_root=str(root))
    check_threads(state_db or STATE_DB, now, alerts, notes)
    check_jobs(root / "jobs", cursor, now, alive or pid_alive, alerts, notes)
    check_quota(caches or CACHES, now, alerts, notes)
    new_docs_cursor = check_docs(root, main_repo or MAIN_REPO, cursor, alerts, notes)

    alerts_path = watch_dir / "alerts.jsonl"
    with alerts_path.open("a", encoding="utf-8") as fh:
        for row in alerts.rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    alive_path = watch_dir / "agavaibh_alive.json"
    alive_path.write_text(json.dumps({"utc": iso_z(now), "host": socket.gethostname()}),
                          encoding="utf-8")
    new_cursor = {"last_pass_utc": iso_z(now),
                  "docs_cursor_sha": new_docs_cursor or cursor.get("docs_cursor_sha")}
    cursor_path.write_text(json.dumps(new_cursor), encoding="utf-8")
    return {"utc": iso_z(now), "host": socket.gethostname(), "dry_run": dry_run,
            "data_root": str(root), "alerts": len(alerts.rows),
            "by_kind": alerts.by_kind(), "notes": notes}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-token tree watchdog: one check pass, alerts only.")
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True,
                        help="write alerts.jsonl only, send nothing (default ON)")
    args = parser.parse_args(argv)
    summary = run_pass(dry_run=args.dry_run)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
