"""Offline contract for the two-module Helium trial. No provider or real permissions."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json

import pytest

from reality_engine.scripts import proposal_guard as guard


@pytest.fixture
def trial(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "REPORTS", tmp_path)
    job = tmp_path / "2026-12-20_helium_scope" / "job"
    job.mkdir(parents=True)
    ledger = tmp_path / "ledger"
    for name in guard.SOURCES:
        (job / name).write_text(name)
    frozen = job.parent / "freeze.json"
    frozen.write_text(json.dumps({"inputs": guard._inputs(job)}))
    key = hashlib.sha256(b"worker").hexdigest()

    def ask(name, tool="read_file", session="worker", **extra):
        event = dict(hookEventName="PreToolUse", lastUserInput=guard.MARKER,
                     conversationId=session, modelName="gemini-helium-high",
                     toolCall=dict(name=tool, args=dict(Path=job.as_posix()+"/"+name, **extra)))
        return guard.decide(event, ledger)["decision"]

    assert ask("brief.txt") == "deny"
    guard.start_scope(key, job.parent.name, ledger, guard._digest(frozen))
    request = job.parent / "request.json"
    request.write_text(json.dumps(dict(session=key, dependency="units.json", reason="Need unit mapping")))

    def review(choice="approve"):
        guard.review_scope(key, ledger, choice, guard._digest(request))

    return ask, review, job, ledger / (key + ".grant")


def test_pause_request_and_only_exact_decision(trial):
    ask, review, job, grant = trial
    assert ask("brief.txt") == ask("adapter.cjs") == "allow"
    with pytest.raises(ValueError):
        review()
    assert ask("normalise.cjs", "write_file", Content="x") == "deny"
    assert ask("units.json") == ask("brief.txt") == "deny"
    assert ask("approval.json", "write_file", Content="approve") == "deny"
    assert ask("units.json") == "deny"
    with pytest.raises(ValueError):
        guard.review_scope(grant.stem, grant.parent, "approve", "0"*64)
    review()
    assert ask("normalise.cjs", "write_file", Content="x") == "deny"
    assert ask("units.json", session="new") == ask("units.json", extra="x") == "deny"
    assert ask("units.json") == "allow"
    assert ask("units.json") == "deny"
    for name in ("brief.txt", "adapter.cjs", "other.txt", "grader.py", "units.json.", "../job/units.json"):
        assert ask(name) == "deny"
    for tool in ("run_command", "edit_file", "call_mcp_tool", "write_to_file"):
        assert ask("normalise.cjs", tool, Content="x") == "deny"
    for name in ("summary.cjs", "published.cjs", "units.json", "normalise.cjs:alt", "../job/normalise.cjs"):
        assert ask(name, "write_file", Content="x") == "deny"
    for value in ("", "x"*16385, 1):
        assert ask("normalise.cjs", "write_file", Content=value) == "deny"
    assert ask("normalise.cjs", "write_file", Content="x", Target="x") == "deny"
    for name in guard.OUTPUTS:
        with ThreadPoolExecutor(4) as pool:
            result = list(pool.map(lambda _: ask(name, "write_file", Content="x"), range(6)))
        assert result.count("allow") == 1
        assert ask(name, "write_file", Content="retry") == "deny"
        (job / name).write_bytes(b"x")
    assert ask("units.json") == "deny"
    with pytest.raises(FileExistsError):
        review()
    with pytest.raises(ValueError):
        guard.start_scope(grant.stem, job.parent.name, grant.parent, guard._digest(job.parent / "freeze.json"))


@pytest.mark.parametrize("field,value", [("dependency", "grader.py"), ("reason", " "), ("session", "other")])
def test_invalid_request(trial, field, value):
    ask, review, job, _ = trial
    assert ask("units.json") == "deny"
    path = job.parent / "request.json"
    path.write_text(json.dumps({**json.loads(path.read_bytes()), field: value}))
    with pytest.raises(ValueError):
        review()
    assert ask("units.json") == "deny"


def test_rejection_terminal(trial):
    ask, review, *_ = trial
    assert ask("units.json") == "deny"
    review("reject")
    with pytest.raises(FileExistsError):
        review()
    assert ask("units.json") == ask("brief.txt") == "deny"
    assert ask("normalise.cjs", "write_file", Content="x") == "deny"


def test_direct_decision_write_never_allowed(trial):
    ask, review, job, permit = trial
    assert ask("units.json") == "deny"
    decision = permit.with_suffix(".decision")
    payload = json.dumps(dict(decision="approve", grant=guard._digest(permit),
                              request=guard._digest(job.parent/"request.json")))
    request = dict(hookEventName="PreToolUse", lastUserInput="approve",
                   modelName="gemini-helium-high", conversationId="worker",
                   toolCall=dict(name="write_file", args=dict(Path=decision.as_posix(), Content=payload)))
    assert guard.decide(request, permit.parent) == guard.DENY
    assert not decision.exists()
    assert ask("units.json") == "deny"
    review()
    assert guard.decide(request, permit.parent) == guard.DENY


@pytest.mark.parametrize("when", ["pending", "approved", "first"])
def test_expiry_never_extended(trial, monkeypatch, when):
    ask, review, job, permit = trial
    assert ask("units.json") == "deny"
    if when != "pending":
        review()
    if when == "first":
        assert ask("units.json") == "allow"
        assert ask("normalise.cjs", "write_file", Content="x") == "allow"
        (job/"normalise.cjs").write_bytes(b"x")
    monkeypatch.setattr(guard.time, "time", lambda: json.loads(permit.read_bytes())["expires"])
    with pytest.raises(ValueError):
        review()
    assert ask("units.json") == "deny"
    for name in guard.OUTPUTS:
        assert ask(name, "write_file", Content="x") == "deny"


@pytest.mark.parametrize("name", [*guard.SOURCES, "../request.json", "../freeze.json", "normalise.cjs"])
def test_modified_files_fail_closed(trial, name):
    ask, review, job, _ = trial
    assert ask("units.json") == "deny"
    review()
    assert ask("units.json") == "allow"
    assert ask("normalise.cjs", "write_file", Content="x") == "allow"
    (job / "normalise.cjs").write_bytes(b"x")
    (job / name).write_text("modified")
    assert ask("summary.cjs", "write_file", Content="y") == "deny"


def test_no_link_or_preflight_retarget(trial):
    ask, review, job, permit = trial
    digest = guard._digest(job.parent / "freeze.json")
    assert ask("other.txt", session="other") == "deny"
    with pytest.raises(ValueError):
        guard.start_scope(hashlib.sha256(b"other").hexdigest(), job.parent.name, permit.parent, digest)
    assert ask("units.json") == "deny"
    review()
    (job.parent / "link").hardlink_to(job / "units.json")
    assert ask("units.json") == "deny"


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_decision_cli_requires_digest(action, tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    # Invalid session is intentional. A malformed CLI must never fall through
    # to the stdin hook (it returns exit 0 with a deny JSON).
    cli = [sys.executable, "-I", "-B", str(Path(guard.__file__)), action, "invalid"]
    missing = subprocess.run(cli, input="", text=True, capture_output=True, cwd=tmp_path)
    assert missing.returncode and "SESSION REQUEST" in missing.stderr
    parsed = subprocess.run(cli + ["a"*64], input="", text=True, capture_output=True, cwd=tmp_path)
    assert parsed.returncode and "Expected a known restricted conversation" in parsed.stderr
