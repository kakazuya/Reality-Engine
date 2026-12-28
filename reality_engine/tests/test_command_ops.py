"""Offline router, real disposable Git repositories, and stdio wire checks."""
import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

import pytest

from reality_engine.scripts import command_ops as ops
from reality_engine.scripts import role_router as rr

NOW = datetime.fromisoformat("2026-12-26T17:00:00+05:30")
DEADLINE = (NOW + timedelta(seconds=60)).isoformat()
JOB = "pc-" + "1" * 32


@pytest.fixture
def area(tmp_path, monkeypatch):
    monkeypatch.setattr(ops, "COMMAND", tmp_path)
    monkeypatch.setattr(ops, "now", lambda: NOW)
    monkeypatch.setattr(rr, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(rr.hp_go, "linked", lambda: False)
    monkeypatch.delenv("T3_MSI_ENVIRONMENT_ID", raising=False)
    (tmp_path / "jobs").mkdir()
    (tmp_path / "RELEASE_QUEUE.md").write_text("| Item | Branch / commit | State | Checker | Due |\n")
    (tmp_path / "brief.md").write_text("Self-contained: yes\nReview: " + "a"*40 + "\ncheck this")
    monkeypatch.setattr(ops, "status", lambda *a: dict(status="open_held", dispatch_before=DEADLINE))
    def reserve(cfg, cache, ledger, role, **kwargs):
        windows = {"codex/primary": dict(remaining_pct=90, resets_at=(NOW+timedelta(hours=24)).isoformat(),
                                         observed_at=NOW.isoformat())}
        result = rr.rank(cfg, windows, {}, role, NOW, author=kwargs["author"])
        return dict(result, status="reserved" if result["target"] else "unavailable",
                    dispatch_before=DEADLINE)
    monkeypatch.setattr(rr, "reserve_and_verify", reserve)
    return tmp_path


def test_dispatch(area, monkeypatch):
    monkeypatch.setenv("T3_MSI_ENVIRONMENT_ID", "test-link")
    plan = ops.dispatch("review", "claude", "brief.md")
    assert plan["machine"] == "MSI"
    assert plan["delegate_task"]["target"] == dict(ops.ASTRA, environmentId="test-link")
    assert plan["job"] in ops.queue() and "reserved review claude | gpt" in ops.queue()
    (area / "work.md").write_text("Fix the PC store")
    assert ops.dispatch("complex_solo", "gemini", "work.md")["machine"] == "PC"


@pytest.mark.parametrize("options", [{"reasoningEffort": "high"}, {"reasoningEffort": "medium"},
                                      {"reasoningEffort": "medium", "serviceTier": "fast"}])
def test_bad_astra(area, options):
    with pytest.raises(ValueError, match="Astra"):
        ops.checked_target({"target": dict(ops.ASTRA, options=options)}, set(), {})


@pytest.mark.parametrize("clock", ["06:30", "09:29", "11:30", "15:29"])
def test_deepseek(area, monkeypatch, clock):
    cfg = rr.read(rr.POLICY)
    result = dict(target=ops.DEEP, ranked=[dict(name="deepseek")])
    assert ops.checked_target(result, set(), cfg) == "deepseek"
    for change in [dict(model=ops.DEEP["model"]+"-fast"), dict(options={"variant": "high"})]:
        with pytest.raises(ValueError, match="standard max"):
            ops.checked_target(dict(target=dict(ops.DEEP, **change)), set(), cfg)
    monkeypatch.setattr(ops, "now", lambda: datetime.fromisoformat("2026-12-22T"+clock+":00+05:30"))
    with pytest.raises(ValueError, match="peak"):
        ops.checked_target(result, set(), cfg)


@pytest.mark.parametrize("role,author,machine", [
    ("review", "astra", "PC"), ("review", "unknown", "PC"), ("test", "gpt", "PC"),
    ("review", "claude", "unknown"), ("review", "claude", "HP"), ("bad", "gpt", "PC")])
def test_no_route(area, role, author, machine):
    with pytest.raises(ValueError):
        ops.dispatch(role, author, "brief.md", machine)
    assert "reserved" not in ops.queue()


def test_bad_brief_or_hold(area, monkeypatch):
    monkeypatch.setattr(ops, "status", lambda *a: {"status": "reconcile_held"})
    with pytest.raises(ValueError, match="fresh hold"):
        ops.dispatch("review", "claude", "brief.md")
    for text in ["", "No SHA", "Review: abc"]:
        (area / "brief.md").write_text(text)
        with pytest.raises(ValueError):
            ops.dispatch("review", "claude", "brief.md")
    (area / "brief.md").write_text("Needs PC stores")
    with pytest.raises(ValueError, match="Self-contained"):
        ops.dispatch("implementation", "gpt", "brief.md", "MSI")
    assert "reserved" not in ops.queue()


@pytest.fixture
def release(area, monkeypatch):
    root = area / "repo"
    root.mkdir()
    monkeypatch.setattr(ops, "ROOT", root)
    git = ops.git
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("config", "commit.gpgsign", "false")
    (root / "tasks").mkdir()
    (root / ops.STATE).write_text("# State\n## Next action\n- remaining\n")
    git("add", ".")
    git("commit", "-m", "base")
    git("switch", "-c", "work")
    (root / "sample.py").write_text("value = 1\n")
    (root / "guide.md").write_text("sample.py has one value\n")
    (root / "other.txt").write_text("out of scope\n")
    git("add", ".")
    git("commit", "-m", "work")
    sha = git("rev-parse", "HEAD")
    git("switch", "main")
    report = dict(branch="work", commit=sha, author="claude", reviewer="gpt",
                  state="Reviewed sample", verdict="GO")
    ops.replace_queue(ops.queue(), ops.queue()+f"| {JOB} | {sha} | reserved review claude | gpt | {DEADLINE} |\n")
    monkeypatch.setattr(ops, "status", lambda *a: dict(status="finished"))
    with rr.ledger(rr.LEDGER, write=True) as jobs:
        jobs[JOB] = dict(verified=True, finished=DEADLINE, before=dict(role="review", alias="astra_medium"))
    return report, area / "jobs" / (JOB+".json")


@pytest.mark.parametrize("named", [True, False])
def test_land(release, named):
    report, path = release
    if named:
        report["files"] = ["guide.md", "sample.py"]
    path.write_text(json.dumps(report))
    before = ops.queue(), ops.git("rev-parse", "HEAD")
    assert ops.land(JOB)["status"] == "dry_run"
    assert before == (ops.queue(), ops.git("rev-parse", "HEAD"))
    assert not ops.git("status", "--porcelain")
    result = ops.land(JOB, True)
    assert result["commit"] in ops.queue()
    assert (ops.ROOT / "other.txt").exists() != named
    assert len(ops.git("show", "-s", "--format=%P").split()) == (1 if named else 2)
    assert "Reviewed sample" in ops.git("show", "HEAD:tasks/STATE.md")
    assert not ops.git("status", "--porcelain")
    with pytest.raises(ValueError):
        ops.land(JOB, True)


@pytest.mark.parametrize("change", [
    dict(verdict="NO-GO"), dict(commit="b"*40), dict(author="gpt"), dict(reviewer="claude"),
    dict(state=""), dict(state="x"*4000), dict(files=[]), dict(files=["sample.py"]),
    dict(files=["guide.md", "../bad"]), dict(files=["guide.md", "tasks/STATE.md"]), dict(branch="main")])
def test_refusal(release, change):
    report, path = release
    path.write_text(json.dumps(dict(report, **change)))
    before = ops.queue(), ops.git("rev-parse", "HEAD")
    with pytest.raises(ValueError):
        ops.land(JOB, True)
    assert before == (ops.queue(), ops.git("rev-parse", "HEAD"))
    assert not ops.git("status", "--porcelain")


@pytest.mark.parametrize("case", ["missing GO", "missing STATE", "dirty", "staged", "unverified",
                                  "duplicate", "self", "wrong branch", "moved"])
def test_missing_evidence(release, monkeypatch, case):
    report, path = release
    if case == "missing STATE":
        ops.git("rm", "tasks/STATE.md")
        ops.git("commit", "-m", "missing")
    elif case in ("dirty", "staged"):
        (ops.ROOT / ops.STATE).write_text("local")
        if case == "staged":
            ops.git("add", ops.STATE)
    elif case == "unverified":
        monkeypatch.setattr(ops, "status", lambda *a: dict(status="finished_without_match"))
    elif case == "duplicate":
        ops.replace_queue(ops.queue(), ops.queue()*2)
    elif case == "self":
        report["author"] = "gpt"
        ops.replace_queue(ops.queue(), ops.queue().replace("claude", "gpt"))
    elif case == "wrong branch":
        ops.git("switch", "work")
    elif case == "moved":
        ops.git("branch", "-f", "work", "main")
    if case != "missing GO":
        path.write_text(json.dumps(report))
    before = ops.queue(), ops.git("rev-parse", "HEAD"), ops.git("status", "--porcelain")
    with pytest.raises((ValueError, FileNotFoundError)):
        ops.land(JOB, True)
    assert before == (ops.queue(), ops.git("rev-parse", "HEAD"), ops.git("status", "--porcelain"))


def test_stdio():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        params = StdioServerParameters(command=sys.executable, args=["-I", "-B", str(Path(ops.__file__)), "serve"])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            assert {t.name for t in (await client.list_tools()).tools} == {"dispatch", "land"}
            result = await client.call_tool("dispatch", dict(role="review", author_family="gpt",
                                                             task_file="missing.md", serviceTier="fast"))
            assert "serviceTier" in result.content[0].text
    asyncio.run(run())


def test_hp_and_auto_fallback(area, monkeypatch):
    (area / "build.md").write_text("Self-contained: yes\nImplement in the linked checkout")
    monkeypatch.setattr(rr.hp_go, "linked", lambda: True)
    calls = []
    def reserve(*args, **kwargs):
        calls.append(kwargs["machine"])
        return dict(status="reserved", target=ops.DEEP, dispatch_before=DEADLINE,
                    ranked=[dict(name="deepseek")])
    monkeypatch.setattr(rr, "reserve_and_verify", reserve)
    monkeypatch.setattr(rr, "hp_dispatch_target",
                        lambda *a, **kw: dict(ops.DEEP, environmentId="hp-link"))
    plan = ops.dispatch("implementation", "claude", "build.md")
    assert calls == ["HP"] and plan["delegate_task"]["target"]["environmentId"] == "hp-link"
    assert "hp-link" not in ops.queue()
    monkeypatch.setattr(rr, "reserve_and_verify", lambda *a, **kw:
                        dict(status="unavailable", blocked=[]) if kw["machine"] == "HP" else reserve(*a, **kw))
    (area / "build.md").write_text("Self-contained: yes\nDifferent job")
    assert ops.dispatch("implementation", "claude", "build.md")["machine"] == "PC"


def test_reject_expiry_and_self_check(area, monkeypatch):
    with pytest.raises(ValueError, match="author"):
        ops.checked_target({"target": ops.ASTRA}, {"gpt"}, {})
    monkeypatch.setattr(ops, "now", lambda: NOW + timedelta(seconds=61))
    with pytest.raises(ValueError, match="expired"):
        ops.dispatch("review", "claude", "brief.md")


def test_no_overwrite(release):
    report, path = release
    report["files"] = ["sample.py", "guide.md"]
    path.write_text(json.dumps(report))
    (ops.ROOT / "sample.py").write_text("local = 3")
    ops.git("add", "sample.py")
    ops.git("commit", "-m", "competing change")
    with pytest.raises(ValueError, match="main changed"):
        ops.land(JOB, True)
    assert (ops.ROOT / "sample.py").read_text() == "local = 3"


def test_queue_write_failure(release, monkeypatch):
    report, path = release
    path.write_text(json.dumps(report))
    def fail(*args):
        raise OSError("busy queue")
    monkeypatch.setattr(ops, "replace_queue", fail)
    with pytest.raises(ValueError, match="reconcile queue") as error:
        ops.land(JOB, True)
    assert ops.git("rev-parse", "HEAD") in str(error.value)


@pytest.mark.parametrize("named", [True, False])
def test_hook_failure_rolls_back_and_retries(release, named):
    report, path = release
    if named:
        report["files"] = ["sample.py", "guide.md"]
    path.write_text(json.dumps(report))
    hooks = ops.ROOT / ".git" / "hooks"
    ops.git("config", "core.hooksPath", hooks.as_posix())
    hook = hooks / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n", newline="\n")
    hook.chmod(0o755)
    (ops.ROOT / "local.txt").write_text("leave alone")
    def snapshot():
        return (ops.git("rev-parse", "HEAD"), ops.git("status", "--porcelain"), ops.queue(),
                (ops.ROOT / ops.STATE).read_bytes(), (ops.ROOT / "local.txt").read_bytes())
    before = snapshot()
    assert "ssd_write_lint" in ops.land(JOB)["checked"]
    with pytest.raises(ValueError, match="commit failed"):
        ops.land(JOB, True)
    assert snapshot() == before
    assert not (ops.ROOT / ".git/MERGE_HEAD").exists()
    hook.write_text("#!/bin/sh\nexit 0\n", newline="\n")
    assert ops.land(JOB, True)["status"] == "merged"


@pytest.mark.parametrize("role", ["review", "complex_solo"])
def test_duplicate_reserves_once(area, monkeypatch, role):
    brief = area / "brief.md"
    if role == "complex_solo":
        brief.write_text("Implement this change")
    first = ops.dispatch(role, "claude", brief.name)
    if role == "review":
        brief.write_text(brief.read_text() + " with another sample")
    monkeypatch.setattr(rr, "reserve_and_verify", lambda *a, **kw: pytest.fail("duplicate hold"))
    with pytest.raises(ValueError, match="duplicate dispatch"):
        ops.dispatch(role, "claude", brief.name)
    assert ops.queue().count(first["job"]) == 1


def test_orphan_hold_blocks_retry(area, monkeypatch):
    reserve = rr.reserve_and_verify
    def persist(*args, **kwargs):
        with rr.ledger(rr.LEDGER, write=True) as jobs:
            jobs[kwargs["job"]] = dict(finished=None)
        return reserve(*args, **kwargs)
    monkeypatch.setattr(rr, "reserve_and_verify", persist)
    monkeypatch.setattr(ops, "replace_queue", lambda *a: (_ for _ in ()).throw(OSError("busy")))
    with pytest.raises(ValueError, match="busy"):
        ops.dispatch("review", "claude", "brief.md")
    with pytest.raises(ValueError, match="duplicate dispatch"):
        ops.dispatch("review", "claude", "brief.md")


def test_tight_state_replaces_only_own_line(release):
    report, path = release
    report.update(files=["guide.md", "sample.py"], state="Review complete. " * 20)
    path.write_text(json.dumps(report))
    current = "# State\n## Next action\n- Land 123abcdef old\n- keep this\n"
    (ops.ROOT / ops.STATE).write_text(current.ljust(3998, "x") + "\n")
    ops.git("add", ops.STATE)
    ops.git("commit", "-m", "busy state")
    ops.land(JOB, True)
    state = (ops.ROOT / ops.STATE).read_text()
    assert len(state) <= 4000 and "- keep this" in state and "123abcdef" not in state
    assert report["commit"][:9] in state
    assert report["state"].strip() in ops.git("log", "-1", "--format=%B")


def test_failed_candidate_add(release, monkeypatch):
    report, path = release
    path.write_text(json.dumps(report))
    git = ops.git
    def fail_add(*args, **kwargs):
        if args[0] == "add":
            raise ValueError("add failed")
        return git(*args, **kwargs)
    monkeypatch.setattr(ops, "git", fail_add)
    with pytest.raises(ValueError, match="add failed"):
        ops.land(JOB, True)
    assert not git("status", "--porcelain")
    assert not (ops.ROOT / ".git/MERGE_HEAD").exists()


@pytest.mark.parametrize("case", ["staged", "state", "parent", "moved"])
def test_concurrent_writer_survives(release, monkeypatch, case):
    """Schedule the other writer at the candidate commit or the final Git update."""
    report, path = release
    git = ops.git
    if case == "parent":
        git("switch", "work")
        (ops.ROOT / "newdir").mkdir()
        (ops.ROOT / "newdir/n.md").write_text("reviewed")
        git("add", "newdir/n.md")
        git("commit", "-m", "nested doc")
        git("switch", "main")
        sha = git("rev-parse", "work")
        ops.replace_queue(ops.queue(), ops.queue().replace(report["commit"], sha))
        report.update(files=["newdir/n.md"], commit=sha)
    path.write_text(json.dumps(report))
    original = git("rev-parse", "HEAD")
    worktrees = git("worktree", "list", "--porcelain")
    queue = ops.queue()
    writes = []

    def interleave(*args, cwd=None):
        if cwd and args[0] == "commit" and case in ("staged", "moved"):
            assert cwd != ops.ROOT
            (ops.ROOT / "theirs.txt").write_text("mine")
            git("add", "theirs.txt")
            writes.append(case)
            if case == "staged":
                raise ValueError("commit failed")
            git("commit", "-m", "other writer")
        if args[:2] == ("merge", "--ff-only") and case in ("state", "parent"):
            assert cwd is None
            if case == "parent":
                (ops.ROOT / "newdir").write_text("mine")
            else:
                with (ops.ROOT / ops.STATE).open("a") as stream:
                    stream.write("- other agent note\n")
            writes.append(case)
        return git(*args, cwd=cwd)

    monkeypatch.setattr(ops, "git", interleave)
    with pytest.raises(ValueError):
        ops.land(JOB, True)
    assert writes == [case] and ops.queue() == queue
    assert git("diff", "--cached", "--name-only") == ("theirs.txt" if case == "staged" else "")
    if case == "moved":
        assert git("log", "-1", "--format=%s") == "other writer"
    else:
        assert git("rev-parse", "HEAD") == original
        assert git("worktree", "list", "--porcelain") == worktrees
    if case == "state":
        assert (ops.ROOT / ops.STATE).read_text().endswith("- other agent note\n")
    elif case == "parent":
        assert (ops.ROOT / "newdir").read_text() == "mine"
        with pytest.raises(ValueError, match="blocked landing directory"):
            ops.land(JOB)
    else:
        assert (ops.ROOT / "theirs.txt").read_text() == "mine"
    assert not (ops.ROOT / ".git/MERGE_HEAD").exists()
    assert not (ops.ROOT / "guide.md").exists()


def update_review(report, path):
    sha = ops.git("rev-parse", "work")
    ops.replace_queue(ops.queue(), ops.queue().replace(report["commit"], sha))
    report["commit"] = sha
    path.write_text(json.dumps(report))


@pytest.mark.parametrize("repair", [False, True])
def test_candidate_tracker(release, repair):
    report, path = release
    git = ops.git
    row = "- T-007 | OPEN | P2 | example | accept: python -c pass | from: test | opened 2026-12-26\n"
    for branch, copies in [("main", 2 if repair else 1), ("work", 1 if repair else 2)]:
        git("switch", branch)
        (ops.ROOT / "tasks/TASKS.md").write_text("## Data\n" + row * copies)
        (ops.ROOT / "tasks/TASKS_DONE.md").write_text("# Done\n")
        git("add", "tasks")
        git("commit", "-m", "tracker base")
        if branch == "main":
            git("switch", "work")
            git("merge", "--no-edit", "main")
    git("switch", "main")
    update_review(report, path)
    if repair:
        assert "docs/ledgers/TASKS_LEDGER.md" in ops.land(JOB)["paths"]
        ops.land(JOB, True)
        assert "T-007" in git("show", "HEAD:docs/ledgers/TASKS_LEDGER.md")
    else:
        for apply in (False, True):
            with pytest.raises(ValueError, match="T-007 appears in both"):
                ops.land(JOB, apply)
        assert not git("status", "--porcelain")


def test_main_only_hooks_and_ledger(release, monkeypatch):
    report, path = release
    git = ops.git
    script = ops.ROOT / "reality_engine/scripts/doc_ledger.py"
    script.parent.mkdir(parents=True)
    monkeypatch.delenv("DSH_RULE_EVENTS", raising=False)
    for name in ("doc_ledger.py", "doc_gate.py", "ssd_write_lint.py", "rule_ledger.py"):
        (script.parent / name).write_bytes(Path(ops.__file__).with_name(name).read_bytes())
    git("add", ".")
    git("commit", "-m", "include ledger writer")
    git("switch", "work")
    git("merge", "--no-edit", "main")
    git("switch", "main")
    update_review(report, path)
    hooks = ops.ROOT / ".git/hooks"
    git("config", "core.hooksPath", hooks.as_posix())
    marker = path.parent / "markers"
    def install(name, body):
        hook = hooks / name
        hook.write_text('#!/bin/sh\n[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || exit 0\n'
                        + f'echo {name} >> "{marker.as_posix()}"\n' + body + "\n", newline="\n")
        hook.chmod(0o755)
    install("pre-commit", "exit 1")
    with pytest.raises(ValueError, match="commit failed"):
        ops.land(JOB, True)
    install("pre-commit", "python reality_engine/scripts/doc_ledger.py staged || true\n"
                          "exec python reality_engine/scripts/doc_gate.py")
    install("commit-msg", 'exec python reality_engine/scripts/doc_gate.py --commit-msg "$1"')
    install("post-commit", "exit 0")
    ops.land(JOB, True)
    assert marker.read_text().splitlines() == ["pre-commit", "pre-commit", "commit-msg", "post-commit"]
    ledger = git("show", "HEAD:docs/ledgers/STATE_LEDGER.md")
    events = (ops.ROOT / "tasks/efficiency/rule_events.jsonl").read_text()
    assert "pre-commit" in events and "commit-msg" in events
    assert ledger.count("branch main") == 1 and "Reviewed sample" in ledger


def test_dirty_generated_ledger(release):
    report, path = release
    path.write_text(json.dumps(report))
    ledger = ops.ROOT / "docs/ledgers/STATE_LEDGER.md"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("another writer")
    with pytest.raises(ValueError, match="dirty landing"):
        ops.land(JOB, True)
    assert ledger.read_text() == "another writer"


def test_candidate_reports_stay_private_until_fast_forward(release, monkeypatch):
    report, path = release
    git = ops.git
    live = path.parent / "live-reports"
    live.mkdir()
    log = path.parent / "shared-events.jsonl"
    monkeypatch.setenv("DSH_RULE_EVENTS", str(log))
    monkeypatch.setenv("REALITY_REPORTS_DIR", str(live))
    scripts = ops.ROOT / "reality_engine/scripts"
    scripts.mkdir(parents=True)
    for name in ("task_board.py", "ticket_board_report.py"):
        (scripts / name).write_bytes(Path(ops.__file__).with_name(name).read_bytes())
    git("add", "reality_engine")
    git("commit", "-m", "report scripts")
    git("switch", "work")
    git("merge", "--no-edit", "main")
    (ops.ROOT / "tasks/TASKS.md").write_text(
        "## Data\n- T-007 | OPEN | P2 | example | accept: python -c pass | from: test | opened 2026-12-26\n")
    git("add", "tasks")
    git("commit", "-m", "tracker change")
    git("switch", "main")
    report["files"] = ["tasks/TASKS.md", "guide.md"]
    update_review(report, path)
    hooks = ops.ROOT / ".git/hooks"
    git("config", "core.hooksPath", hooks.as_posix())
    hook = hooks / "post-commit"
    hook.write_text("""#!/bin/sh
[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || exit 0
echo event >> "$DSH_RULE_EVENTS"
changed=$(git diff-tree --no-commit-id --name-only -r HEAD)
top=$(git rev-parse --show-toplevel)
echo "$changed" | grep -q '^tasks/TASKS' && python "$top/reality_engine/scripts/ticket_board_report.py" >/dev/null
echo "$changed" | grep -q '^tasks/RULINGS.md' && python "$top/reality_engine/scripts/standing_rules_report.py" >/dev/null
exit 0
""", newline="\n")
    hook.chmod(0o755)
    head = git("rev-parse", "HEAD")
    expected = {"ticket_board.xlsx", "ticket_board.html"}

    def refuse(*args, cwd=None):
        if args[:2] == ("merge", "--ff-only"):
            raise ValueError("forced ff refusal")
        result = git(*args, cwd=cwd)
        if cwd and args[0] == "commit":
            assert expected <= {p.name for p in (cwd / ".git/reports").iterdir()}
        return result

    monkeypatch.setattr(ops, "git", refuse)
    ops.land(JOB)
    assert not list(live.iterdir())
    with pytest.raises(ValueError, match="forced ff refusal"):
        ops.land(JOB, True)
    assert git("rev-parse", "HEAD") == head and not list(live.iterdir()) and not log.exists()
    monkeypatch.setattr(ops, "git", git)
    assert "output_failures" not in ops.land(JOB, True)
    assert expected <= {p.name for p in live.iterdir()}
    assert log.read_text().splitlines() == ["event"]


def test_publish_rulings_only_from_main(release, monkeypatch):
    calls = []
    def record(command, **kwargs):
        calls.append((Path(command[-1]), kwargs["cwd"]))
    monkeypatch.setattr(ops.subprocess, "run", record)
    assert ops.publish_outputs(["tasks/RULINGS.md", ops.STATE], b"") == []
    assert calls == [(ops.ROOT / "reality_engine/scripts/standing_rules_report.py", ops.ROOT)]
