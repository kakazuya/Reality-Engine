"""Policy register: one JSON register, one CLI, expiry, checks and readers."""
from __future__ import annotations

import json
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from reality_engine.scripts import policy

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
HEAD = "## 2026-12-22 | Models and keys"
NEVER_HEAD = "tasks/RULINGS.md ## Never"
NEVER_IDS = ("never-keys", "never-manual-dumps", "never-amounts", "never-push", "never-spend")
MISSING_IDS = (
    "never-halt-reading", "authors-never-check", "no-docs-no-merge", "openkodo",
    "muse-contributor-on", "settle-threads", "limit-ratios", "machine-order",
    "mission-mode", "daily-ingest", "raw-on-drive", "personal-folders",
    "replies-english", "verbatim-first", "banks", "work-process", "free-models",
    "investing-limits", "colab-audio", "news-sources", "no-paid-reading",
)


def _rule(**kw):
    row = {
        "id": "r1", "kind": "ruling", "subject": "s1", "text": "one rule",
        "scope": "all", "from": "2026-12-01", "until": None, "source": HEAD,
        "set_by": "the owner", "enforced_by": "agents read it", "replaces": None,
        "ended": None,
    }
    row.update(kw)
    return row


def _data(*rules):
    return {"version": 1, "rules": list(rules), "history": []}


def _tmp_root(tmp_path):
    v = tmp_path / "docs" / "rulings" / "RULINGS_VERBATIM.md"
    v.parent.mkdir(parents=True)
    v.write_text("# ver\n## Known heading\n> quote\n", encoding="utf-8")
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tasks / "RULINGS.md").write_text("# rulings\n## Never\n- never text\n## How we work\n- work\n", encoding="utf-8")
    return tmp_path


def test_shipped_register_is_valid_corrected_and_private():
    data = policy.load(policy.POLICY)
    assert policy.check(data, root=policy.ROOT, now=NOW) == []
    by_id = {r["id"]: r for r in data["rules"]}
    for need in (*NEVER_IDS, *MISSING_IDS):
        assert need in by_id, need
    for r in data["rules"]:
        assert re.search(r"(?i)owner", " ".join(str(r.get(k, "")) for k in ("text", "set_by", "subject"))) is None, r["id"]
        if r["id"] == "never-manual-dumps":
            assert "private Manual Dumps folder" in r["text"] and "\\" not in r["text"]
    for r in data["rules"]:
        if r["source"] == NEVER_HEAD:
            assert r["id"] in NEVER_IDS
    assert by_id["write-200gb"]["ended"] is None
    assert by_id["write-200gb"]["set_by"] == "command"
    assert by_id["write-200gb"]["until"] == "event: the owner or command changes it"
    assert by_id["claude-full-till-reset"]["until"].startswith("event:")
    assert "PC and MSI share one, HP has its own" in by_id["two-go-accounts"]["text"]
    assert "PC and MSI share one, HP has its own" in by_id["two-go-accounts"]["text"]
    assert "openai-budget" not in by_id and "openai-billing" in by_id and "openai-daily-cap" in by_id
    assert by_id["openai-daily-cap"]["set_by"] == "command"
    assert by_id["deepseek-hours"]["source"] == "tasks/RULINGS.md ## Models and keys"
    assert by_id["deepseek-standard"]["source"] == "tasks/RULINGS.md ## Models and keys"
    assert by_id["daily-sitrep"]["source"] == "## 2026-12-23 03:50 and 03:55, Northern Command War Room"
    assert by_id["daily-sitrep"]["from"] == "2026-12-23"
    assert "files verified on gdrive_neo" in by_id["first-rule"]["text"]
    for name in ("openkodo", "muse-contributor-on", "settle-threads", "limit-ratios"):
        assert by_id[name]["source"].startswith("## 2026-12-23 ")  # his own words, no longer the handover
        assert "words" not in by_id[name]
    texts = " ".join(r["text"] for r in data["rules"])
    for phrase in ("T3 delegate_task over raw shell", "No PostgreSQL", "Roman Hinglish",
                   "Type a document by its pages", "tasks/JOURNAL.md at 400k", "Start files: STATE 4,000"):
        assert phrase.casefold() in texts.casefold(), phrase


def test_show_order_roles_providers_machines_cap_and_named_cuts():
    data = policy.load(policy.POLICY)
    never_texts = [r["text"] for r in data["rules"] if r["source"] == NEVER_HEAD]

    def shown(kw):
        out = policy.show_text(data, now=NOW, **kw)
        lines = out.splitlines()
        assert lines[0] == "Policy in force:"
        assert [l[3:] for l in lines[1:6]] == never_texts, "Never list must be first and whole"
        temp = [l for l in lines[6:] if l.startswith("T: ")]
        rest = [l for l in lines[6:] if not l.startswith("T: ") and not l.startswith("+")]
        assert lines[6:6 + len(temp)] == temp, "temporary rules must follow the Never list"
        assert all(l.startswith("T: ") for l in lines[6:6 + len(temp)])
        if rest and temp:
            assert lines.index(temp[-1]) < lines.index(rest[0])
        assert len(out) <= 1500, (kw, len(out))
        return out, lines

    plans, plines = shown(dict(role="planning", machine="Perfect_Machine"))
    for text in ("personal info (name, account, location, holdings, keys)",
                 "near-zero hallucinations", "Never sit idle", "OpenAI API daily cap",
                 "OpenAI API billing is off", "Two OpenCode Go accounts"):
        assert text in plans, text
    assert "DeepSeek off-peak" not in plans and "deepseek-hours" not in plines[-1]
    cut = plines[-1]
    assert cut.startswith("+") and "investing-limits" in cut and "authors-never-check" not in cut

    for machine in ("MSI", "HP", "Perfect_Machine"):
        out, lines = shown(dict(role="worker", machine=machine, provider="opencode"))
        for text in ("DeepSeek off-peak only", "DeepSeek on Go: max effort", "OpenAI API daily cap",
                     "personal info (name, account, location, holdings, keys)", "Two OpenCode Go accounts"):
            assert text in out, (machine, text)
        assert ("MSI/User2_HP: write max 200 GB/device" in out) == (machine != "Perfect_Machine")
        assert "No GPU work" not in out  # ended on 24 Dec 2026: wall power
        assert "write-200gb" not in out if machine == "Perfect_Machine" else True
        assert lines[-1].startswith("+") and ("authors-never-check" in lines[-1] or "Authors never check" in out)
        assert "machine-order" not in lines[-1] and "investing-limits" not in out

    without_provider = policy.show_text(data, role="worker", machine="MSI", now=NOW)
    assert "DeepSeek off-peak" not in without_provider and "deepseek-hours" not in without_provider
    assert len(without_provider) <= 1500


def test_never_list_prints_first_even_with_tiny_limit():
    data = policy.load(policy.POLICY)
    out = policy.show_text(data, role="planning", machine="Perfect_Machine", now=NOW, limit=10)
    lines = out.splitlines()
    assert lines[0] == "Policy in force:"
    assert all(r["text"] in out for r in data["rules"] if r["source"] == NEVER_HEAD)
    assert len(lines) == 7 and lines[-1].startswith("+") and "claude-floor" in lines[-1]
    assert all(not l.startswith("T: ") for l in lines[1:6])


def test_expiry_semantics_events_and_ended_rules():
    dated = _rule(kind="temporary", id="dated", until="2026-12-24", source=HEAD)
    assert policy.is_active(dated, datetime(2026, 12, 23, 23, 59, tzinfo=timezone(timedelta(hours=5, minutes=30))))
    end = datetime(2026, 12, 24, 0, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert not policy.is_active(dated, end) and policy.is_expired(dated, end)
    stamp = _rule(kind="temporary", id="stamp", until="2026-12-24T00:00:00Z", source=HEAD)
    before = datetime(2026, 12, 24, 5, 29, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert policy.is_active(stamp, before) and not policy.is_expired(stamp, before)
    assert policy.is_expired(stamp, before + timedelta(minutes=1))
    event = _rule(kind="temporary", id="event", until="event: never", source=HEAD)
    assert policy.is_active(event, NOW) and not policy.is_expired(event, NOW)
    ended = _rule(id="ended", ended={"at": NOW.isoformat(), "reason": "done"})
    assert "ended" not in policy.show_text(_data(dated, ended), now=NOW)
    assert "r1" not in policy.show_text(_data(dated, ended), now=NOW)


def test_add_end_locked_append_only_and_lock_ignored():
    path = Path(policy.POLICY).with_name("policy.json")
    ignored = (Path(policy.ROOT) / ".gitignore").read_text(encoding="utf-8")
    assert "reality_engine/scripts/policy.lock" in ignored
    tmp = path.parent / ".tmp-test-policy.json"
    base = ["--policy", str(tmp)]
    try:
        assert policy.main([*base, "add", "--id", "temp1", "--kind", "temporary",
                            "--text", "temporary rule", "--scope", "all", "--from", "2026-12-23",
                            "--until", "2026-12-24", "--source", HEAD, "--set-by", "the owner",
                            "--enforced-by", "agents read it"]) == 0
        assert tmp.exists() and tmp.with_suffix(".lock").exists()
        assert policy.main([*base, "end", "temp1", "--reason", "done"]) == 0
        data = json.loads(tmp.read_text(encoding="utf-8"))
        assert len(data["rules"]) == 1 and data["rules"][0]["ended"]["reason"] == "done"
        assert [e["event"] for e in data["history"]] == ["add", "end"]
        before = tmp.read_bytes()
        assert policy.main([*base, "end", "temp1", "--reason", "again"]) == 1
        assert tmp.read_bytes() == before
    finally:
        for p in (tmp, tmp.with_suffix(".lock")):
            p.unlink(missing_ok=True)


def test_show_and_check_never_write_register_or_history(tmp_path, capsys):
    path = tmp_path / "policy.json"
    data = _data(
        _rule(id="old-temp", kind="temporary", text="old temporary instruction", **{"until": "2026-12-22"}),
        _rule(id="current", text="current rule"),
    )
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    args = ["--policy", str(path), "--now", NOW.isoformat()]
    assert policy.main([*args, "show"]) == 0
    assert "current rule" in capsys.readouterr().out and "old temporary instruction" not in capsys.readouterr().out
    assert policy.main([*args, "check"]) == 0
    assert path.read_bytes() == before
    assert path.with_suffix(".lock").exists() is False or path.with_suffix(".lock").stat().st_size == 0


def test_broken_register_is_loud_one_line_everywhere_and_stops_nothing(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert policy.main(["--policy", str(bad), "show"]) == 1
    out = capsys.readouterr().out.strip()
    assert out.startswith("POLICY REGISTER BROKEN:") and "\n" not in out
    bad.write_text(json.dumps(_data(_rule(id="bad", scope="not-a-scope", until="whenever"))), encoding="utf-8")
    assert policy.main(["--policy", str(bad), "show"]) == 1
    assert capsys.readouterr().out.strip().startswith("POLICY REGISTER BROKEN:")
    with pytest.raises(ValueError):
        policy.load(bad)

    root = tmp_path / "root"
    (root / "reality_engine" / "scripts").mkdir(parents=True)
    (root / "reality_engine" / "scripts" / "policy.json").write_text("{broken", encoding="utf-8")
    from reality_engine.scripts import load_context
    line = load_context.policy_block(root)
    assert line.startswith("POLICY REGISTER BROKEN:") and "\n" not in line

    server = Path(policy.ROOT) / "plugins" / "dsh-worker" / "server"
    shutil.copy2(Path(policy.__file__), root / "reality_engine" / "scripts" / "policy.py")
    import sys
    if str(server) not in sys.path:
        sys.path.insert(0, str(server))
    import context_pack
    block = context_pack._policy_block(root, role="worker", machine="MSI", provider="opencode")
    assert block.strip().startswith("POLICY REGISTER BROKEN:") and block.count("\n") == 1

    from reality_engine.scripts import hp_worker
    monkeypatch.setattr(policy, "show_or_broken", lambda *a, **k: "POLICY REGISTER BROKEN: bad register")
    hp = hp_worker.compose_brief("# Task\n", job_id="hp-1", paths=hp_worker.job_parts("hp-1"), dbs=[], test_cmd=None)
    assert "POLICY REGISTER BROKEN: bad register" in hp


def test_real_wake_tick_announces_expiry_once_outside_git_and_not_dry_or_worktree(tmp_path, monkeypatch):
    from reality_engine.scripts import command_wake as wake, dispatch
    monkeypatch.setattr(dispatch, "notify", lambda **k: None)
    bad_policy = tmp_path / "policy.json"
    data = _data(
        _rule(id="old", kind="temporary", text="old temporary rule", source=HEAD, **{"until": "2026-12-22"}),
        _rule(id="keep", text="kept rule"),
    )
    bad_policy.write_text(json.dumps(data), encoding="utf-8")
    before = bad_policy.read_bytes()
    monkeypatch.setattr(policy, "POLICY", bad_policy)
    wake.DEFAULT_ROOT = tmp_path / "wake"

    sent = []
    def sender(thread, msg):
        sent.append((thread, msg)); return True
    present = lambda: {"present": [], "machines": ["PC", "MSI", "HP"]}
    monkeypatch.setattr(wake, "real_present", present)
    ts = int(datetime(2026, 12, 24, 12, tzinfo=timezone(timedelta(hours=5, minutes=30))).timestamp())
    common = dict(now=ts, sender_fn=sender,
                  quota_fn=lambda: {"pct": 90, "resets_at": None, "age_s": 0},
                  thread_fn=lambda th: ("idle", ts - 60))

    # A worktree (not the main checkout) never announces or writes told state.
    monkeypatch.setattr(wake, "MAIN_CHECKOUT", tmp_path / "elsewhere")
    wake.run_once(root=wake.DEFAULT_ROOT, present_fn=present, **common)
    assert not any("policy expired" in m for _, m in sent) and not (wake.DEFAULT_ROOT / "policy_told.json").exists()

    # The real tick announces once, keeps the told ledger beside wake state, never edits policy.json.
    monkeypatch.setattr(wake, "MAIN_CHECKOUT", wake.REPO_ROOT)
    wake.run_once(root=wake.DEFAULT_ROOT, present_fn=present, **common)
    notices = [m for _, m in sent if "policy expired" in m]
    assert len(notices) == 1 and "old: old temporary rule" in notices[0]
    assert (wake.DEFAULT_ROOT / "policy_told.json").exists()
    wake.run_once(root=wake.DEFAULT_ROOT, present_fn=present, **common)
    assert len([m for _, m in sent if "policy expired" in m]) == 1
    assert bad_policy.read_bytes() == before

    # A dry run never announces or records told ids.
    dry_root = tmp_path / "drywake"
    wake.DEFAULT_ROOT = dry_root
    before_dry = len(sent)
    out = wake.run_once(root=dry_root, dry=True, **common)
    assert len(sent) == before_dry and not any("policy expired" in m for _, m in out.get("would_send", []))
    assert not (dry_root / "policy_told.json").exists()


def test_real_wake_tick_reports_broken_register_once_and_stops_nothing(tmp_path, monkeypatch):
    from reality_engine.scripts import command_wake as wake, dispatch
    monkeypatch.setattr(dispatch, "notify", lambda **k: None)
    bad = tmp_path / "policy.json"; bad.write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(policy, "POLICY", bad)
    root = tmp_path / "wake"
    monkeypatch.setattr(wake, "DEFAULT_ROOT", root)
    monkeypatch.setattr(wake, "MAIN_CHECKOUT", wake.REPO_ROOT)
    sent = []
    monkeypatch.setattr(wake, "real_present", lambda: {"present": [], "machines": ["PC", "MSI", "HP"]})
    ts = int(NOW.timestamp())
    kw = dict(root=root, now=ts, sender_fn=lambda t, m: (sent.append((t, m)), True)[1],
              quota_fn=lambda: {"pct": 90, "resets_at": None, "age_s": 0},
              thread_fn=lambda th: ("idle", ts - 60))
    out = wake.run_once(**kw)
    lines = [m for _, m in sent if m.startswith("POLICY REGISTER BROKEN:")]
    assert len(lines) == 1 and "\n" not in lines[0]
    assert out["busy"] is False and out.get("broken") is False
    wake.run_once(**kw)
    assert len([1 for _, m in sent if m.startswith("POLICY REGISTER BROKEN:")]) == 1


def test_check_sources_scripts_conflicts_quotes_and_privacy(tmp_path):
    root = _tmp_root(tmp_path)
    (root / "tasks" / "RULINGS.md").write_text(
        "# rulings\n## Never\n- never\n## How we work\n- still quoting the old text\n", encoding="utf-8")
    (root / "docs" / "RULINGS_full.md").parent.mkdir(parents=True, exist_ok=True)
    script = root / "reality_engine" / "scripts" / "role_router.json"
    script.parent.mkdir(parents=True)
    script.write_text(json.dumps({"allocator": {"blocked_ist": {"deepseek": {
        "weekdays": [0], "intervals": [["01:00", "02:00"]]}}}}), encoding="utf-8")
    data = _data(
        _rule(id="old", kind="temporary", subject="old", text="the old text", source=HEAD, until="2026-12-22"),
        _rule(id="nosrc", subject="nosrc", source="## Missing heading"),
        _rule(id="a", subject="shared", text="first active"),
        _rule(id="b", subject="shared", text="second active"),
        _rule(id="hourswrong", subject="hours", enforced_by={
            "script": "reality_engine/scripts/role_router.json",
            "check": "allocator.blocked_ist.deepseek",
            "value": {"weekdays": [0, 1], "intervals": [["06:30", "09:30"]]}}),
        _rule(id="neverone", subject="never", source=NEVER_HEAD),
        _rule(id="handoverbad", subject="hb", source="HANDOVER 23 Dec"),
        _rule(id="handoverok", subject="ho", source="HANDOVER 23 Dec", words="to be recorded"),
        _rule(id="namebad", subject="privacy", set_by="Owner"),
        _rule(id="rulingok", subject="rule", source="tasks/RULINGS.md ## How we work"),
    )
    text = "\n".join(policy.check(data, root=root, now=NOW))
    assert "no source" in text and "nosrc" in text
    assert "two active rules" in text and "shared" in text
    assert "expired but still quoted" in text and "old" in text
    assert "script value differs" in text and "hourswrong" in text
    assert "handoverbad" in text and "handoverok" not in text
    assert "personal name in text field: namebad" in text
    assert "neverone" not in text and "rulingok" not in text


def test_session_start_and_briefs_carry_policy_machine_and_provider(monkeypatch):
    from reality_engine.scripts import load_context
    rendered = load_context.build()
    assert rendered.startswith("# Policy in force"), rendered[:80]
    assert "Never print or copy keys or configs." in rendered.split("## Next action")[0]

    from reality_engine.scripts import hp_worker
    text = hp_worker.compose_brief("# Task\n", job_id="hp-1", paths=hp_worker.job_parts("hp-1"),
                                   dbs=[], test_cmd=None)
    assert "Policy in force" in text and "--role worker --machine HP --provider opencode" in text
    assert "DeepSeek off-peak only" in text and "OpenAI API daily cap" in text

    server = str(Path(policy.ROOT) / "plugins" / "dsh-worker" / "server")
    import sys
    if server not in sys.path:
        sys.path.insert(0, server)
    import context_pack
    assert context_pack.host_machine("User2") == "MSI"
    assert context_pack.host_machine("User2_HP") == "HP"
    assert context_pack.host_machine("Perfect_Machine") == "Perfect_Machine"
    assert context_pack.host_machine("PC") == "Perfect_Machine"
    msi = context_pack._policy_block(policy.ROOT, role="worker", machine="MSI", provider="opencode")
    assert "Policy in force" in msi and "MSI/User2_HP: write max 200 GB/device" in msi
    assert "DeepSeek off-peak only" in msi and "OpenAI API daily cap" in msi
    pc = context_pack._policy_block(policy.ROOT, role="worker", machine=context_pack.host_machine("Perfect_Machine"),
                                    provider="opencode")
    assert "use its GPU fully" in pc and "write-200gb" not in pc
    import core
    assert all(v.get("provider") == "opencode" for v in core.WORKER_MODELS.values())
    source = Path(core.__file__).read_text(encoding="utf-8")
    assert 'machine="MSI"' not in source

@pytest.mark.parametrize("flags", [[], ["-I", "-B"]])
def test_session_start_run_as_a_file_shows_the_register(flags, tmp_path):
    import subprocess
    root = Path(__file__).resolve().parents[2]
    code = ("import runpy,sys; m=runpy.run_path(sys.argv[1]); "
            "print(m['policy_block'](machine='PC').encode('ascii','replace').decode())")
    out = subprocess.run([sys.executable, *flags, "-c", code, str(root / "reality_engine/scripts/load_context.py")],
                         cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.startswith("# Policy in force"), out.stdout[:200] + out.stderr[-300:]
