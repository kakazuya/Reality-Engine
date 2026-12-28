"""Policy contract for Antigravity's proposal-only workspace hook."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from reality_engine.scripts import proposal_guard as guard


def event(user=guard.MARKER, tool="run_command", session="test"):
    return dict(hookEventName="PreToolUse", lastUserInput=user, conversationId=session,
                toolCall={"name":tool,"args":{"private":"must-not-be-recorded"}})


@pytest.mark.parametrize("tool", ["run_command", "write_file", "read_file", "call_mcp_tool",
                                  "edit_file", "unknown_tool", "browser_click", "spawn_agent"])
def test_no_tool_for_marked_request(tmp_path, tool):
    assert guard.decide(event(tool=tool), tmp_path) == guard.DENY
    records = list(tmp_path.glob("*.jsonl"))
    assert len(records) == 1
    assert json.loads(records[0].read_text()) == {"tool":tool,"decision":"deny"}


def test_root_and_child_stay_locked(tmp_path):
    first = dict(event(),rootConversationId="parent")
    assert guard.decide(first,tmp_path)==guard.DENY
    assert guard.decide(event("continue"),tmp_path)==guard.DENY
    assert guard.decide(dict(event("continue",session="new"),rootConversationId="parent"),tmp_path)==guard.DENY
    assert guard.decide(event("continue",session="other"),tmp_path)=={}


def test_ordinary_session_preserves_provider_policy(tmp_path):
    assert guard.decide(event("ordinary"),tmp_path)=={}
    assert not list(tmp_path.iterdir())


def test_helium_delegate_without_marker_and_unrelated_interactive_thread(tmp_path):
    request = event("Act as the test sub-agent for this task.\n\nRead a file.")
    assert guard.decide(dict(request, modelName="gemini-4-neon"), tmp_path) == {}
    assert guard.decide(dict(request, modelName="gemini-helium-high"), tmp_path) == guard.DENY
    assert guard.decide(event("continue"), tmp_path) == guard.DENY
    normal = dict(event("my regular chat", session="manual"), modelName="gemini-helium")
    assert guard.decide(normal, tmp_path) == {}


@pytest.mark.parametrize("data", ["", "{}", "null", "[]", '{"hookEventName":"PreToolUse"}'])
def test_unreadable_hook_stdin_prints_deny_with_zero_status(data):
    cmd = [sys.executable, "-I", "-B", str(Path(guard.__file__))]
    out = subprocess.run(cmd, input=data, text=True, capture_output=True, check=True)
    assert json.loads(out.stdout)==guard.DENY


def test_audit_error_blocks(monkeypatch,tmp_path,capsys):
    from io import StringIO
    bad = tmp_path / "file"
    bad.write_text("obstruction")
    monkeypatch.setattr(guard,"LOG",bad)
    monkeypatch.setattr(sys,"stdin",StringIO(json.dumps(event())))
    guard.main()
    assert json.loads(capsys.readouterr().out)==guard.DENY


def test_registration_covers_all_tools():
    path=Path(guard.__file__).resolve().parents[2]/".agents/hooks.json"
    rule=json.loads(path.read_bytes())["re-proposal-guard"]
    assert rule["enabled"] is True
    check, = rule["PreToolUse"]
    assert check["matcher"]==".*"
    assert "proposal_guard.py" in check["hooks"][0]["command"]

@pytest.fixture
def assigned(tmp_path, monkeypatch):
    import hashlib
    monkeypatch.setattr(guard, "REPORTS", tmp_path)
    batch = "2026-12-20_helium_edit"
    job = tmp_path / batch / "job"
    job.mkdir(parents=True)
    (job / "brief.txt").write_text("test")
    ledger = tmp_path / "ledger"
    guard.decide(event(), ledger)
    key = hashlib.sha256(b"test").hexdigest()
    guard.grant(key, batch, ledger)

    def ask(name, file, session="test", **other):
        request = event("continue", name, session)
        request.update(modelName="gemini-helium-high", rootConversationId="test")
        request["toolCall"]["args"] = dict(Path=job.as_posix()+"/"+file, **other)
        return guard.decide(request, ledger)["decision"]

    return ask, job, ledger, key


def test_one_candidate_then_locked(assigned):
    ask, job, ledger, key = assigned
    assert ask("read_file", "brief.txt") == "allow"
    assert ask("write_file", "reader.cjs", Content="candidate") == "allow"
    assert ask("write_file", "reader.cjs", Content="again") == "deny"
    assert ask("read_file", "brief.txt") == "deny"
    with pytest.raises(FileExistsError):
        guard.grant(key, job.parent.name, ledger)
    assert "candidate" not in (ledger / (key+".jsonl")).read_text()


def test_no_ambient_authority(assigned):
    ask, job, ledger, key = assigned
    assert ask("read_file", "brief.txt", session="other") == "deny"
    assert ask("write_file", "reader.cjs", Content="x", session="other") == "deny"
    assert ask("write_file", "reader.cjs", Content="x", Target="grader.txt") == "deny"
    assert ask("read_file", "grader.txt") == "deny"
    assert ask("write_file", "reader.cjs", Content="x"*16385) == "deny"
    for name in ("edit_file", "run_command", "read_url", "call_mcp_tool", "write_to_file"):
        assert ask(name, "reader.cjs", Content="x") == "deny"
    (job/"reader.cjs").write_text("existing")
    assert ask("write_file", "reader.cjs", Content="x") == "deny"


@pytest.mark.parametrize("file", ["brief.txt", "grader.txt", "other.txt", "../outside.txt",
                                  "reader.cjs:alt", "reader.cjs.", "reader.cjs ", "x/../reader.cjs"])
def test_only_named_output(assigned, file):
    ask, *_ = assigned
    assert ask("write_file", file, Content="x") == "deny"


def test_timeout(assigned, monkeypatch):
    ask, job, ledger, key = assigned
    expiry = json.loads((ledger / (key+".grant")).read_text())["expires"]
    monkeypatch.setattr(guard.time, "time", lambda: expiry)
    assert ask("read_file", "brief.txt") == "deny"
    assert ask("write_file", "reader.cjs", Content="x") == "deny"


def test_concurrent_grant_use(assigned):
    from concurrent.futures import ThreadPoolExecutor
    ask, *_ = assigned
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: ask("write_file", "reader.cjs", Content="x"), range(8)))
    assert results.count("allow") == 1


def test_cannot_reissue_or_retarget_grant(assigned):
    ask, job, ledger, key = assigned
    with pytest.raises(ValueError):
        guard.grant("f" * 64, job.parent.name, ledger)
    with pytest.raises(ValueError):
        guard.grant(key, "../real_project", ledger)
    assert ask("write_file", "reader.cjs", Content="") == "deny"
    assert ask("write_file", "reader.cjs", Content="candidate") == "allow"


def test_grant_rejects_another_provider(assigned):
    _, job, ledger, _ = assigned
    request = event("continue", "read_file")
    request["toolCall"]["args"] = {"Path": (job/"brief.txt").as_posix()}
    request["modelName"] = "gemini-4-neon"
    assert guard.decide(request, ledger) == guard.DENY


def test_changed_brief_blocks_both_actions(assigned):
    ask, job, *_ = assigned
    (job / "brief.txt").write_text("changed")
    assert ask("read_file", "brief.txt") == "deny"
    assert ask("write_file", "reader.cjs", Content="candidate") == "deny"


def test_linked_brief_blocks_access(assigned):
    ask, job, *_ = assigned
    (job.parent / "link.txt").hardlink_to(job / "brief.txt")
    assert ask("read_file", "brief.txt") == "deny"
