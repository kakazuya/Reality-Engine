import datetime as dt
import json
import sqlite3

from reality_engine.scripts import usage_report as ur

SINCE = dt.datetime(2026, 12, 9, 0, 0, tzinfo=dt.timezone.utc)
UNTIL = dt.datetime(2026, 12, 10, 0, 0, tzinfo=dt.timezone.utc)  # 24h window


def _cache(path, name, windows, checked="2026-12-09T23:30:00Z"):
    body = {"enabled": True, "installed": True,
            "usageLimits": {"checkedAt": checked, "windows": windows}}
    (path / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")


def _w(wid, used, reset):
    return {"id": wid, "usedPercent": used, "resetsAt": reset}


def _fixtures(tmp_path):
    """Tiny fake sources with the same shapes as the real ones."""
    quota = tmp_path / "quota_log.jsonl"
    rows = []
    # claude lane: 5h 10->30 inside one window (+20), weekly 40->44 (+4) over the window
    for checked, five, week in (("2026-12-09T01:00:00Z", 10, 40),
                                ("2026-12-09T06:00:00Z", 30, 44),
                                ("2026-12-08T01:00:00Z", 0, 36)):  # before window: pair must not count
        rows.append({"lane": "claude", "checkedAt": checked, "five_used": five,
                     "five_reset": "2026-12-09T12:00:00+00:00", "week_used": week,
                     "week_reset": "2026-12-11T18:00:00+00:00"})
    quota.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")

    caches = tmp_path / "caches"
    caches.mkdir()
    _cache(caches, "claudeAgent", [_w("five_hour", 30, "2026-12-10T12:00:00Z"),
                                   _w("seven_day", 44, "2026-12-11T18:00:00Z")])
    _cache(caches, "antigravity", [_w("gemini-5h", 50, "2026-12-10T05:00:00Z"),
                                   _w("gemini-weekly", 60, "2026-12-13T13:34:00Z")])

    # Claude session files: proj/<session>.jsonl, one inside, one outside the window
    proj = tmp_path / "claude" / "proj"
    proj.mkdir(parents=True)
    sid = "11111111-2222-3333-4444-555555555555"
    lines = [
        {"timestamp": "2026-12-09T02:00:00Z", "message": {"model": "claude-sonnet-5-5", "usage": {
            "input_tokens": 10, "output_tokens": 20, "cache_creation_input_tokens": 30,
            "cache_read_input_tokens": 40}}},
        {"timestamp": "2026-12-09T03:00:00Z", "message": {"model": "claude-sonnet-5-5", "usage": {
            "input_tokens": 1, "output_tokens": 2, "cache_creation_input_tokens": 3,
            "cache_read_input_tokens": 4}}},
        {"timestamp": "2026-12-08T03:00:00Z", "message": {"model": "claude-opus-5-5", "usage": {
            "input_tokens": 999, "output_tokens": 999, "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0}}},
        {"timestamp": "2026-12-09T04:00:00Z", "message": {"content": "no usage here"}},
    ]
    (proj / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    (proj / "plain.jsonl").write_text("", encoding="utf-8")

    # OpenCode db: tokens in session_message.data JSON; a secret in a forbidden
    # table must never reach the report.
    oc = tmp_path / "opencode.db"
    con = sqlite3.connect(oc)
    con.execute("CREATE TABLE session_v2 (id TEXT, title TEXT, model TEXT)")
    con.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, "
                "seq INTEGER, time_created INTEGER, time_updated INTEGER, data TEXT)")
    con.execute("CREATE TABLE session_part (message_id TEXT, session_id TEXT, data TEXT)")
    con.execute("CREATE TABLE account (secret TEXT)")
    con.execute("INSERT INTO account VALUES ('DO-NOT-PRINT-SECRET')")
    con.execute("INSERT INTO session_v2 VALUES ('ses1', 'Worker thread', '{}')")
    t_in = int(dt.datetime(2026, 12, 9, 5, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
    data = {"tokens": {"input": 100, "output": 50, "reasoning": 10, "cache": {"read": 1000, "write": 5}},
            "model": {"id": "muse-ember-1.1-free", "providerID": "opencode", "variant": "max"},
            "cost": 0}
    con.execute("INSERT INTO session_message (id,session_id,type,seq,time_created,time_updated,data) "
                "VALUES ('m1','ses1','assistant',1,?,?,'{}')", (t_in, t_in))
    con.execute("UPDATE session_message SET data=? WHERE id='m1'", (json.dumps(data),))
    con.execute("INSERT INTO session_message (id,session_id,type,seq,time_created,time_updated,data) "
                "VALUES ('m2','ses1','assistant',2,?,?,'{}')", (t_in + 1000, t_in + 1000))
    con.commit()
    con.close()

    # T3 state: one orchestrator thread (payload carries the Claude session id and model)
    t3 = tmp_path / "statev2.sqlite"
    con = sqlite3.connect(t3)
    con.execute("CREATE TABLE orchestration_v2_projection_threads "
                "(thread_id TEXT, title TEXT, provider_instance_id TEXT, payload_json TEXT, "
                "created_at TEXT, updated_at TEXT)")
    con.execute("CREATE TABLE orchestration_v2_projection_runs "
                "(thread_id TEXT, provider_instance_id TEXT, status TEXT, requested_at TEXT, completed_at TEXT)")
    payload = {"modelSelection": {"model": "claude-sonnet-5-5"}, "ref": sid}
    con.execute("INSERT INTO orchestration_v2_projection_threads VALUES "
                "('th1','W1 orchestrator: rebuild','claudeAgent',?,'2026-12-09T01:00:00Z','2026-12-09T10:00:00Z')",
                (json.dumps(payload),))
    con.execute("INSERT INTO orchestration_v2_projection_threads VALUES "
                "('th2','W2 orchestrator: forecaster','antigravity',?,'2026-12-09T02:00:00Z','2026-12-09T05:00:00Z')",
                (json.dumps({"modelSelection": {"model": "gemini-4-hydrogen"}}),))
    con.execute("INSERT INTO orchestration_v2_projection_threads VALUES "
                "('th3','ordinary thread','claudeAgent','{}','2026-12-09T02:00:00Z','2026-12-09T05:00:00Z')")
    for status, req, comp in (("completed", "2026-12-09T01:05:00Z", "2026-12-09T02:00:00Z"),
                              ("failed", "2026-12-09T03:00:00Z", "2026-12-09T03:30:00Z"),
                              ("running", "2026-12-09T09:00:00Z", None)):
        con.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('th1','claudeAgent',?,?,?)",
                    (status, req, comp))
    con.commit()
    con.close()

    objective = tmp_path / "objective"
    objective.mkdir()
    (objective / "W1_log.md").write_text("work\nHANDOVER: lane <15%\nstopped\n", encoding="utf-8")
    (objective / "W2_log.md").write_text("work, no handover yet\n", encoding="utf-8")
    return {"quota": quota, "caches": caches, "claude": tmp_path / "claude",
            "opencode": oc, "t3": t3, "objective": objective}


def _build(tmp_path):
    f = _fixtures(tmp_path)
    return ur.build_report(SINCE, UNTIL, quota_log=f["quota"], caches=f["caches"],
                           claude_projects=f["claude"], opencode_db=f["opencode"],
                           t3_state=f["t3"], objective_dir=f["objective"])


def test_ist_conversion_and_naive_is_ist():
    assert ur.fmt_ist(ur.parse_time("2026-12-09T22:00:00Z")) == "2026-12-10 03:30 IST"
    assert ur.fmt_ist(ur.parse_time("2026-12-10 03:30")) == "2026-12-10 03:30 IST"


def test_quota_burn_uses_harness_measurement(tmp_path):
    d = _build(tmp_path)
    lanes = {l["lane"]: l for l in d["quota"]["lanes"]}
    assert lanes["claude"]["readings_in_window"] == 2
    assert lanes["claude"]["weekly_used_pct_in_window"] == 4.0
    assert lanes["claude"]["five_used_pct_per_hour"] == round(20 / 24, 3)
    # measured over the whole log by harness_quota.weekly_per_window (d5=30, dw=8 below)
    assert lanes["claude"]["weekly_per_window_pct"] > 0
    assert lanes["claude"]["five_reset_ist"] == "2026-12-10 17:30 IST"
    assert any("unreadable quota-log" in n for n in d["notes"])


def test_claude_tokens_mapped_and_windowed(tmp_path):
    d = _build(tmp_path)
    sess = d["claude_tokens"]["per_session"]
    assert len(sess) == 1 and sess[0]["mapped"] is True
    assert sess[0]["label"] == "W1 orchestrator: rebuild"
    assert (sess[0]["input"], sess[0]["output"], sess[0]["cache_creation"], sess[0]["cache_read"]) \
        == (11, 22, 33, 44)
    assert sess[0]["total"] == 110 and sess[0]["messages"] == 2
    assert d["claude_tokens"]["per_model"][0]["label"] == "claude-sonnet-5-5"


def test_opencode_tokens_from_data_json_and_no_secrets(tmp_path):
    d = _build(tmp_path)
    sess = d["opencode_tokens"]["per_session"]
    assert sess[0]["label"] == "Worker thread" and sess[0]["input"] == 100
    assert sess[0]["total"] == 100 + 50 + 10 + 1000 + 5
    assert d["opencode_tokens"]["per_model"][0]["label"] == "opencode/muse-ember-1.1-free"
    blob = json.dumps(d) + ur.render_html(d)
    assert "DO-NOT-PRINT-SECRET" not in blob


def test_orchestrator_lifetimes_and_handover(tmp_path):
    d = _build(tmp_path)
    threads = {t["title"]: t for t in d["orchestrators"]["threads"]}
    assert set(threads) == {"W1 orchestrator: rebuild", "W2 orchestrator: forecaster"}
    w1 = threads["W1 orchestrator: rebuild"]
    assert w1["provider"] == "claudeAgent" and w1["model"] == "claude-sonnet-5-5"
    assert w1["start_ist"] == "2026-12-09 06:30 IST" and w1["runs"] == 3 and w1["failed_runs"] == 1
    assert w1["lifetime_hours"] == 9.0 and w1["has_handover"] is True
    assert threads["W2 orchestrator: forecaster"]["has_handover"] is False


def test_meaning_paragraph_numbers(tmp_path):
    d = _build(tmp_path)
    assert "claude burns about" in d["meaning"]
    # wpw from fixture log for claude: dw=8 over d5=30 -> 26.67%/window -> 5.33%/hour; week_left 56 -> 10.5h
    assert "5.33% of its weekly quota per orchestrator-hour" in d["meaning"]


def test_main_writes_html_and_json(tmp_path):
    f = _fixtures(tmp_path)
    out = tmp_path / "reports"
    rc = ur.main(["--since", "2026-12-09T00:00:00Z", "--until", "2026-12-10T00:00:00Z",
                  "--out-dir", str(out), "--quota-log", str(f["quota"]), "--caches", str(f["caches"]),
                  "--claude-projects", str(f["claude"]), "--opencode-db", str(f["opencode"]),
                  "--t3-state", str(f["t3"]), "--objective-dir", str(f["objective"])])
    assert rc == 0
    html_path, json_path = out / "2026-12-10_orchestrator_usage.html", out / "2026-12-10_orchestrator_usage.json"
    assert html_path.exists() and json_path.exists()
    body = html_path.read_text(encoding="utf-8")
    assert "Quota burn per paid lane" in body and "What this means" in body
    assert json.loads(json_path.read_text(encoding="utf-8"))["until_ist"] == "2026-12-10 05:30 IST"
    assert "DO-NOT-PRINT-SECRET" not in body


def test_missing_sources_do_not_crash(tmp_path):
    d = ur.build_report(SINCE, UNTIL, quota_log=tmp_path / "no.jsonl", caches=tmp_path / "nope",
                        claude_projects=tmp_path / "nope", opencode_db=tmp_path / "nope.db",
                        t3_state=tmp_path / "nope.sqlite", objective_dir=tmp_path / "nope")
    assert d["quota"]["lanes"] == [] and d["orchestrators"]["threads"] == []
    assert d["notes"]  # skipped sections are noted, not silent
