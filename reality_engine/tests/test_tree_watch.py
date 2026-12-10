"""T-318 tree_watch: fake T3 sqlite (tmp_path only), fake jobs, fake flag,
throwaway git repo. No live store or T3 file is ever touched."""
import datetime as dt
import hashlib
import json
import shutil
import sqlite3
import subprocess

import pytest

from reality_engine.scripts import tree_watch as tw

NOW = dt.datetime(2026, 12, 11, 12, 0, 0, tzinfo=dt.timezone.utc)


def _iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _ago(minutes: float) -> str:
    return _iso(NOW - dt.timedelta(minutes=minutes))


def _model_payload(model: str) -> str:
    return json.dumps({"modelSelection": {"model": model}})


def _make_db(path, threads=(), runs=(), subagents=(), messages=(), turn_items=()):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE orchestration_v2_projection_threads "
                "(thread_id TEXT, title TEXT, updated_at TEXT, archived_at TEXT, deleted_at TEXT, payload_json TEXT)")
    con.execute("CREATE TABLE orchestration_v2_projection_runs "
                "(thread_id TEXT, status TEXT, requested_at TEXT, completed_at TEXT, payload_json TEXT)")
    con.execute("CREATE TABLE orchestration_v2_projection_subagents "
                "(thread_id TEXT, child_thread_id TEXT, status TEXT, updated_at TEXT)")
    con.execute("CREATE TABLE orchestration_v2_projection_messages "
                "(thread_id TEXT, role TEXT, created_at TEXT, updated_at TEXT, payload_json TEXT)")
    con.execute("CREATE TABLE orchestration_v2_projection_turn_items "
                "(thread_id TEXT, type TEXT, status TEXT, updated_at TEXT, payload_json TEXT)")
    con.executemany("INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,?,?)", threads)
    con.executemany("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?)", runs)
    con.executemany("INSERT INTO orchestration_v2_projection_subagents VALUES (?,?,?,?)", subagents)
    con.executemany("INSERT INTO orchestration_v2_projection_messages VALUES (?,?,?,?,?)", messages)
    con.executemany("INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?,?,?,?)", turn_items)
    con.commit()
    con.close()
    return path


def _thread(tid, title="thread", updated=None, payload="{}"):
    return (tid, title, updated or _ago(1), None, None, payload)


def _run(tid, status="running", requested=None, completed=None, payload="{}"):
    return (tid, status, requested or _ago(1), completed, payload)


def _root(tmp_path, name="root"):
    root = tmp_path / name
    (root / "jobs").mkdir(parents=True)
    (root / "flags").mkdir(parents=True)
    (root / "watch").mkdir(parents=True)
    return root


def _pass(tmp_path, root, db, **kw):
    kw.setdefault("caches", tmp_path / "caches")
    kw.setdefault("main_repo", tmp_path / "repo")
    kw.setdefault("alive", lambda pid: True)
    return tw.run_pass(now=kw.pop("now", NOW), data_root=root, state_db=db, **kw)


def _alerts(root):
    path = root / "watch" / "alerts.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _kinds(root):
    return [a["kind"] for a in _alerts(root)]


def test_stalled_child_alerts_and_fresh_thread_does_not(tmp_path):
    db = _make_db(tmp_path / "statev2.sqlite",
                  threads=[_thread("th-stale", "worker stale", updated=_ago(120)),
                           _thread("th-fresh", "worker fresh", updated=_ago(1))],
                  runs=[_run("th-stale", requested=_ago(120)), _run("th-fresh", requested=_ago(1))],
                  messages=[("th-stale", "assistant", _ago(120), _ago(120), "{}")])
    root = _root(tmp_path)
    summary = _pass(tmp_path, root, db)
    assert summary["by_kind"] == {"stalled_child": 1}
    row = _alerts(root)[0]
    assert row["thread_id"] == "th-stale"
    assert row["idle_minutes"] > 20


def test_orphan_alerts_when_parent_done_and_child_runs(tmp_path):
    settled = json.dumps({"settledAt": _ago(50)})
    db = _make_db(tmp_path / "statev2.sqlite",
                  threads=[_thread("parent", "orchestrator", payload=settled), _thread("child", "worker")],
                  runs=[_run("parent", status="completed", requested=_ago(60), completed=_ago(50))],
                  subagents=[("parent", "child", "running", _ago(1))])
    root = _root(tmp_path)
    _pass(tmp_path, root, db)
    assert _kinds(root) == ["orphan"]
    assert _alerts(root)[0]["parent_thread_id"] == "parent"


def test_no_orphan_when_parent_turn_completed_but_thread_unsettled(tmp_path):
    # Live lesson (11 Dec): a parent completing individual runs between turns
    # with settledAt=None is working normally, not settled.
    db = _make_db(tmp_path / "statev2.sqlite",
                  threads=[_thread("parent", "orchestrator"), _thread("child", "worker")],
                  runs=[_run("parent", status="completed", requested=_ago(60), completed=_ago(50))],
                  subagents=[("parent", "child", "running", _ago(1))])
    root = _root(tmp_path)
    _pass(tmp_path, root, db)
    assert "orphan" not in _kinds(root)


def test_depth_alerts_beyond_two(tmp_path):
    subs = [("root", "a", "running", _ago(1)), ("a", "b", "running", _ago(1)),
            ("b", "c", "running", _ago(1))]
    db = _make_db(tmp_path / "statev2.sqlite",
                  threads=[_thread(t) for t in ("root", "a", "b", "c")],
                  subagents=subs)
    root = _root(tmp_path)
    _pass(tmp_path, root, db)
    assert _kinds(root) == ["depth"]
    assert _alerts(root)[0]["thread_id"] == "c"
    assert _alerts(root)[0]["depth"] == 3


def test_rate_limited_recent_only_and_no_payload_leak(tmp_path):
    payload_marker = "PRV-MARKER-TXT"
    db = _make_db(
        tmp_path / "statev2.sqlite",
        threads=[_thread("th1")],
        turn_items=[("th1", "error", "failed", _ago(5),
                     json.dumps({"text": f"Error 429: rate limit, quota exceeded {payload_marker}"})),
                    ("th1", "assistant_message", "completed", _ago(5),
                     json.dumps({"text": "discussing quota policy for the week"})),
                    ("th1", "assistant_message", "completed", _ago(5),
                     json.dumps({"text": "429 rate limit, quota exceeded (quoting the brief)"})),
                    ("th1", "error", "failed", _ago(180),
                     json.dumps({"text": "429 too many requests"}))],
        messages=[("th1", "assistant", _ago(2), _ago(2),
                   json.dumps({"error": {"message": "429 rate limit"}})),
                  ("th1", "assistant", _ago(2), _ago(2),
                   json.dumps({"text": 'quoting "error": "429 rate limit" in discussion'}))])
    root = _root(tmp_path)
    _pass(tmp_path, root, db)
    assert sorted(_kinds(root)) == ["rate_limited", "rate_limited"]
    assert {a["source"] for a in _alerts(root)} == {"turn_item", "message"}
    assert payload_marker not in (root / "watch" / "alerts.jsonl").read_text(encoding="utf-8")


def test_zen_used_alerts_but_opencode_go_does_not(tmp_path):
    db = _make_db(tmp_path / "statev2.sqlite",
                  threads=[_thread("zen", "zen thread", payload=_model_payload("opencode/muse-ember-1.1-free")),
                           _thread("go", "go thread", payload=_model_payload("opencode-go/muse-ember-1.1-free"))],
                  runs=[_run("zen"), _run("go")])
    root = _root(tmp_path)
    _pass(tmp_path, root, db)
    assert _kinds(root) == ["zen_used"]
    assert _alerts(root)[0]["model"] == "opencode/muse-ember-1.1-free"


def _job(root, job_id, **over):
    body = {"job_id": job_id, "cmd": "python -m x", "cwd": str(root), "pid": 424242,
            "state": "running", "started_utc": _ago(60), "ended_utc": None,
            "exit_code": None, "log": "x.log", "host": "agavaibh"}
    body.update(over)
    d = root / "jobs" / job_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "status.json").write_text(json.dumps(body), encoding="utf-8")


def test_job_lost_when_pid_gone(tmp_path):
    db = _make_db(tmp_path / "statev2.sqlite")
    root = _root(tmp_path)
    _job(root, "lost-job")
    _pass(tmp_path, root, db, alive=lambda pid: False)
    assert _kinds(root) == ["job_lost"]
    assert _alerts(root)[0]["job_id"] == "lost-job"


def test_job_finished_only_since_cursor_and_once(tmp_path):
    db = _make_db(tmp_path / "statev2.sqlite")
    root = _root(tmp_path)
    (root / "watch" / "cursor.json").write_text(
        json.dumps({"last_pass_utc": _ago(60)}), encoding="utf-8")
    _job(root, "done-job", state="done", ended_utc=_ago(30), exit_code=0)
    _job(root, "old-job", state="failed", ended_utc=_ago(120), exit_code=1)
    _pass(tmp_path, root, db)
    assert _kinds(root) == ["job_finished"]
    assert _alerts(root)[0]["severity"] == "info"
    _pass(tmp_path, root, db, now=NOW + dt.timedelta(minutes=10))
    assert _kinds(root) == ["job_finished"]  # second pass: cursor advanced, no repeat


def test_quota_low_and_antigravity_cached_threshold(tmp_path):
    caches = tmp_path / "caches"
    caches.mkdir()

    def cache(name, five_used, week_used):
        body = {"enabled": True, "installed": True, "usageLimits": {
            "checkedAt": _iso(NOW),
            "windows": [{"id": "five_hour", "usedPercent": five_used, "resetsAt": "2026-12-12T00:00:00Z"},
                        {"id": "seven_day", "usedPercent": week_used, "resetsAt": "2026-12-18T00:00:00Z"},
                        {"id": "gemini-5h", "usedPercent": five_used, "resetsAt": "2026-12-12T00:00:00Z"},
                        {"id": "gemini-weekly", "usedPercent": week_used, "resetsAt": "2026-12-18T00:00:00Z"}]}}
        (caches / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")

    cache("claudeAgent", 90, 10)     # 10% of 5h left -> under 15%
    cache("antigravity", 50, 10)     # 50% cached left -> under antigravity 55%
    db = _make_db(tmp_path / "statev2.sqlite")
    root = _root(tmp_path)
    _pass(tmp_path, root, db, caches=caches)
    assert sorted(_kinds(root)) == ["quota_low", "quota_low"]
    assert {a["lane"] for a in _alerts(root)} == {"claude", "sv_hydrogen"}


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _commit(repo, name, subject):
    (repo / name).write_text(subject + "\n", encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", subject)
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")
def test_docs_dirty_skips_docs_keeper_commits(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    base = _commit(repo, "a.txt", "[docs-keeper] base docs")
    db = _make_db(tmp_path / "statev2.sqlite")
    root = _root(tmp_path)
    (root / "flags" / "docs_dirty.flag").write_text("", encoding="utf-8")
    (root / "watch" / "cursor.json").write_text(
        json.dumps({"docs_cursor_sha": base, "last_pass_utc": _ago(60)}), encoding="utf-8")
    _commit(repo, "b.txt", "[docs-keeper] more docs")
    _pass(tmp_path, root, db, main_repo=repo)
    assert "docs_dirty" not in _kinds(root)  # keeper-only commits never alert
    _commit(repo, "c.py", "T-999: code change")
    _pass(tmp_path, root, db, main_repo=repo, now=NOW + dt.timedelta(minutes=10))
    assert _kinds(root).count("docs_dirty") == 1
    assert _alerts(root)[-1]["commits"] == 1


def test_subst_missing_falls_back_to_c_root(tmp_path, monkeypatch):
    monkeypatch.delenv("TREE_WATCH_DATA_ROOT", raising=False)
    db = _make_db(tmp_path / "statev2.sqlite")
    fallback = _root(tmp_path, "creality")
    summary = tw.run_pass(now=NOW, data_root=None, state_db=db,
                          caches=tmp_path / "caches", main_repo=tmp_path / "repo",
                          alive=lambda pid: True, d_exists=lambda: False,
                          fallback_root=fallback)
    assert summary["data_root"] == str(fallback)
    assert _kinds(fallback) == ["subst_missing"]
    assert (fallback / "watch" / "agavaibh_alive.json").exists()


def test_dry_run_writes_only_watch_state_and_never_touches_db(tmp_path):
    db = _make_db(tmp_path / "statev2.sqlite",
                  threads=[_thread("th-stale", "stale", updated=_ago(120))],
                  runs=[_run("th-stale", requested=_ago(120))])
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    root = _root(tmp_path)
    _job(root, "lost-job")
    summary = _pass(tmp_path, root, db, alive=lambda pid: False)
    assert summary["dry_run"] is True
    written = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    assert written == ["jobs/lost-job/status.json", "watch/agavaibh_alive.json",
                       "watch/alerts.jsonl", "watch/cursor.json"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    alive = json.loads((root / "watch" / "agavaibh_alive.json").read_text(encoding="utf-8"))
    assert alive["utc"] and alive["host"]
