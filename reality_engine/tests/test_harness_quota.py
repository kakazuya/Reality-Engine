import datetime as dt
import json

from reality_engine.scripts import harness_quota as hq

NOW = dt.datetime(2026, 12, 8, 12, 0, tzinfo=dt.timezone.utc)


def _cache(path, name, windows, checked="2026-12-08T11:30:00Z", enabled=True):
    body = {"enabled": enabled, "installed": True, "usageLimits": {"checkedAt": checked, "windows": windows}}
    (path / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")


def _w(wid, used, reset="2026-12-09T00:00:00Z"):
    return {"id": wid, "usedPercent": used, "resetsAt": reset}


def test_pick_uses_the_tightest_window_and_only_gemini_windows(tmp_path):
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 10), _w("seven_day", 66)])
    _cache(tmp_path, "antigravity", [_w("gemini-5h", 28), _w("gemini-weekly", 7)])
    _cache(tmp_path, "antigravity_neo", [_w("gemini-5h", 50), _w("3p-5h", 0)])
    out = hq.choose(tmp_path, NOW, claude_first_until=None)
    assert [r["left"] for r in out["all"]] == [50.0, 72.0, 34.0, None]
    assert out["pick"]["instanceId"] == "antigravity" and out["pick"]["model"] == "gemini-4-hydrogen"


def test_reset_window_counts_as_full_and_stale_or_disabled_are_skipped(tmp_path):
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 99, "2026-12-08T11:00:00Z")])
    _cache(tmp_path, "antigravity", [_w("gemini-5h", 0)], checked="2026-12-08T01:00:00Z")
    _cache(tmp_path, "antigravity_neo", [_w("gemini-5h", 0)], enabled=False)
    out = hq.choose(tmp_path, NOW, claude_first_until=None)
    assert out["pick"]["instanceId"] == "claudeAgent" and out["pick"]["left"] == 100.0
    assert [r["why"] for r in out["all"]] == ["disabled", "stale", "", "unreadable"]


def test_no_pick_below_the_floor(tmp_path):
    _cache(tmp_path, "claudeAgent", [_w("seven_day", 90)])
    assert hq.choose(tmp_path, NOW, claude_first_until=None)["pick"] is None


def test_claude_first_window(tmp_path):
    later = NOW + dt.timedelta(hours=1)
    _cache(tmp_path, "antigravity", [_w("gemini-5h", 0)])
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 50), _w("seven_day", 95)])
    assert hq.choose(tmp_path, NOW, later)["pick"]["instanceId"] == "claudeAgent"  # under the floor, still Claude
    assert hq.choose(tmp_path, later, later)["pick"]["instanceId"] == "antigravity"  # window over
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 100), _w("seven_day", 60)])
    assert hq.choose(tmp_path, NOW, later)["pick"]["instanceId"] == "antigravity"
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 10), _w("seven_day", 100)])
    out = hq.choose(tmp_path, NOW, later)
    assert out["pick"]["instanceId"] == "antigravity" and "claudeAgent used up" in out["note"]
    body = json.loads((tmp_path / "claudeAgent.json").read_text(encoding="utf-8"))
    body["usageLimits"]["resetCredits"] = {"availableCount": 1}
    (tmp_path / "claudeAgent.json").write_text(json.dumps(body), encoding="utf-8")
    out = hq.choose(tmp_path, NOW, later)
    assert out["pick"] is None and "free reset" in out["note"]


def test_fixed_order_in_the_claude_first_window(tmp_path):
    later = NOW + dt.timedelta(hours=1)
    old = "2026-12-08T01:00:00Z"
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 100)])
    _cache(tmp_path, "antigravity", [_w("gemini-5h", 60)], checked=old)
    _cache(tmp_path, "antigravity_neo", [_w("gemini-5h", 0)])
    _cache(tmp_path, "opencode", [_w("go_rolling", 0)])
    assert hq.choose(tmp_path, NOW, later)["pick"]["instanceId"] == "antigravity"  # before Neo, old reading used
    _cache(tmp_path, "antigravity", [_w("gemini-5h", 100)])
    assert hq.choose(tmp_path, NOW, later)["pick"]["instanceId"] == "antigravity_neo"
    _cache(tmp_path, "antigravity_neo", [_w("gemini-5h", 100)])
    pick = hq.choose(tmp_path, NOW, later)["pick"]
    assert pick["instanceId"] == "opencode" and pick["options"] == {"variant": "max"}
    assert hq.choose(tmp_path, later, later)["pick"] is None  # after the window OpenCode is not used


def test_ember_chains_until_15_dec(tmp_path):
    _cache(tmp_path, "antigravity", [_w("gemini-pro", 10)])
    out = hq.choose(tmp_path, NOW, claude_first_until=None)
    assert out["maker"] == out["pick"] and out["task_chain"] == []  # no Ember provider on: verifier pick
    _cache(tmp_path, "opencode", [])
    out = hq.choose(tmp_path, NOW, claude_first_until=None)
    assert [l["model"] for l in out["task_chain"]] == ["opencode-go/muse-ember-1.1-free", "opencode/muse-ember-1.1-free"]
    assert out["pick"]["instanceId"] == "antigravity"  # verifiers unchanged
    _cache(tmp_path, "muse", [])
    out = hq.choose(tmp_path, NOW, claude_first_until=None)
    assert [l["instanceId"] for l in out["task_chain"]] == ["muse", "opencode", "opencode"]
    assert [l["model"] for l in out["ember_chain"]] == ["opencode-go/muse-ember-1.1-free",
                                                       "opencode/muse-ember-1.1-free", "muse-ember-1.1"]
    assert out["maker"]["options"] == {"reasoningEffort": "max"} and out["maker_alt"]["options"] == {"variant": "max"}
    assert all(l["options"] in ({"variant": "max"}, {"reasoningEffort": "max"}) for l in out["ember_chain"])
    after = dt.datetime(2026, 12, 16, 0, 0, tzinfo=dt.timezone.utc)
    _cache(tmp_path, "antigravity", [_w("gemini-pro", 10)], checked="2026-12-15T23:30:00Z")
    assert hq.choose(tmp_path, after, claude_first_until=None)["maker"]["instanceId"] == "antigravity"


def test_new_threads_on_claude_until_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(hq, "CLAUDE_NEW_THREADS_ON", True)  # superseded 10 Dec; logic kept for reuse
    until = dt.datetime(2026, 12, 11, 18, 0, tzinfo=dt.timezone.utc)
    _cache(tmp_path, "opencode", [])
    _cache(tmp_path, "muse", [])
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 50), _w("seven_day", 30)])
    out = hq.choose(tmp_path, NOW, claude_first_until=until)
    assert out["new_thread"]["instanceId"] == "claudeAgent" and out["new_thread"]["options"] == {"effort": "high"}
    assert out["maker"] == out["maker_alt"] == out["task_chain"][0] == out["new_thread"]
    assert [l["instanceId"] for l in out["task_chain"][1:]] == ["muse", "opencode", "opencode"]
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 95), _w("seven_day", 30)])  # 5% left: back to Ember
    out = hq.choose(tmp_path, NOW, claude_first_until=until)
    assert out["new_thread"]["instanceId"] == "muse" and out["maker_alt"]["instanceId"] == "opencode"
    after = dt.datetime(2026, 12, 11, 18, 1, tzinfo=dt.timezone.utc)
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 10, reset="2026-12-12T00:00:00Z")], checked="2026-12-11T18:00:00Z")
    assert hq.choose(tmp_path, after, claude_first_until=until)["new_thread"]["instanceId"] == "muse"


def test_orchestrator_budget_spreads_weekly_and_hands_over(tmp_path):
    now = dt.datetime(2026, 12, 9, 21, 40, tzinfo=dt.timezone.utc)  # 10 Dec 03:10 IST
    _cache(tmp_path, "claudeAgent", [_w("five_hour", 4, "2026-12-10T01:50:00Z"),
                                      _w("seven_day", 42, "2026-12-11T18:00:00Z")])
    _cache(tmp_path, "antigravity", [_w("gemini-5h", 100, "2026-12-09T22:11:00Z"),
                                     _w("gemini-weekly", 60, "2026-12-13T13:34:00Z")])
    _cache(tmp_path, "antigravity_neo", [_w("gemini-5h", 84, "2026-12-09T22:11:00Z"),
                                         _w("gemini-weekly", 84, "2026-12-12T21:52:00Z"),
                                         {"id": "3p-5h", "usedPercent": 0, "resetsAt": None},
                                         {"id": "3p-weekly", "usedPercent": 0, "resetsAt": None}])
    out = hq.orchestrator_budget(tmp_path, now)
    lanes = {l["lane"]: l for l in out["lanes"]}
    assert set(lanes) == {"claude", "sv_hydrogen", "neo_hydrogen", "neo_claude"}
    assert lanes["sv_hydrogen"]["handover"] and lanes["sv_hydrogen"]["allowance"] == 0
    assert 45 < lanes["claude"]["allowed_pct"] < 56  # 58% over ~8.9 windows at 12.7%/window
    assert lanes["neo_hydrogen"]["allowance"] < 15  # 16% weekly left: kept in reserve
    assert out["orchestrator"]["lane"] == "claude" and out["orchestrator"]["options"] == {"effort": "high"}
    assert lanes["neo_claude"]["options"] == {"thought_level": "high"}
    # after the Gemini 5h reset SV gets its even share back
    later = now + dt.timedelta(minutes=40)
    sv = {l["lane"]: l for l in hq.orchestrator_budget(tmp_path, later)["lanes"]}["sv_hydrogen"]
    assert not sv["handover"] and 15 <= sv["allowance"] <= 20


def test_weekly_per_window_is_measured_from_the_log(tmp_path):
    rows = [{"lane": "claude", "checkedAt": f"2026-12-09T2{i}:00:00Z", "five_used": 20.0 * i,
             "five_reset": "x", "week_used": 30.0 + 2.0 * i, "week_reset": "y"} for i in range(4)]
    assert hq.weekly_per_window(rows, "claude") == 10.0
    assert hq.weekly_per_window(rows[:1], "claude") == hq.DEFAULT_WEEKLY_PER_WINDOW
    assert hq.weekly_per_window([], "neo_claude") == 50.0 and hq.weekly_per_window([], "claude") == hq.DEFAULT_WEEKLY_PER_WINDOW
    log = tmp_path / "q.jsonl"
    hq.append_log(log, [{**rows[0], "model": "m"}], [])
    hq.append_log(log, [{**rows[0], "model": "m"}], hq._read_log(log))
    assert len(hq._read_log(log)) == 1
