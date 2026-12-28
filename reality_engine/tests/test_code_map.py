"""Tests for the selective CodeGraph wrapper (reality_engine/scripts/code_map.py).

No real CodeGraph index is built here: git repositories are temporary and the
tool subprocess is stubbed where a successful call is needed.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from reality_engine.scripts import code_map

REPO = Path(__file__).resolve().parents[2]
SCRIPT = Path(code_map.__file__)

GB = 1024 ** 3


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _commit(repo: Path, message: str = "fixture") -> None:
    assert _git(repo, "add", "-A").returncode == 0
    proc = _git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        message,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.fixture(scope="module")
def shared_repo(tmp_path_factory):
    root = tmp_path_factory.mktemp("code_map_repo")
    main = root / "main"
    main.mkdir()
    assert _git(main, "init", "-q").returncode == 0
    (main / ".gitignore").write_text(".codegraph/\n", encoding="utf-8")
    (main / "a.py").write_text("def assess():\n    return 1\n", encoding="utf-8")
    _commit(main)
    wt = root / "wt"
    proc = _git(main, "worktree", "add", "-q", "-b", "work", str(wt))
    assert proc.returncode == 0, proc.stderr
    return main, wt


@pytest.fixture()
def repo_worktree(shared_repo, monkeypatch):
    main, wt = shared_repo
    monkeypatch.setattr(code_map, "MAIN_REPO", main)
    return main, wt


@pytest.fixture()
def fake_tool(tmp_path, monkeypatch):
    tool_dir = tmp_path / "tools" / "codegraph-1.6.7"
    packages = {
        code_map.PKG_REL: "@colbymchenry/codegraph",
        code_map.PLATFORM_PKG_REL: "@colbymchenry/codegraph-win32-x64",
    }
    for rel, name in packages.items():
        path = tool_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"name": name, "version": code_map.EXPECTED_TOOL_VERSION}),
            encoding="utf-8",
        )
    for rel in (code_map.NODE_REL, code_map.JS_REL):
        path = tool_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    monkeypatch.setattr(code_map, "TOOL_DIR", tool_dir)
    return tool_dir


@pytest.fixture()
def plenty_resources(monkeypatch):
    monkeypatch.setattr(code_map, "available_memory_bytes", lambda: 16 * GB)
    monkeypatch.setattr(code_map, "free_disk_bytes", lambda path: 200 * GB)


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _make_junction_or_symlink(link: Path, target: Path) -> bool:
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return proc.returncode == 0
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_link(link: Path) -> None:
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True, timeout=30)
    else:
        if link.exists() or link.is_symlink():
            link.unlink()


def test_gate_uses_files_three_or_cross_module():
    assert code_map.check_gate("W", 1, False)["use"] is False
    assert code_map.check_gate("W", 2, False)["use"] is False
    assert code_map.check_gate("W", 3, False)["use"] is True
    assert code_map.check_gate("W", 1, True)["use"] is True
    assert code_map.check_gate("W", 0, True)["use"] is True
    assert "skip" in code_map.check_gate("W", 2, False)["reason"]
    assert "use" in code_map.check_gate("W", 3, False)["reason"]
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.check_gate("W", -1, False)
    assert exc.value.reason == "invalid_input"


def test_docstring_quotes_trial_and_thresholds_live_in_one_place():
    doc = code_map.__doc__ or ""
    assert "45-51%" in doc
    assert "59-64%" in doc
    assert "MORE" in doc
    assert code_map.THRESHOLDS["min_change_files"] == 3
    assert code_map.THRESHOLDS["default_max_chars"] == 12_000
    assert code_map.THRESHOLDS["min_free_memory_gb"] == 3.0
    assert code_map.THRESHOLDS["min_free_disk_gb"] == 40.0


def test_check_cli_prints_json():
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            str(SCRIPT),
            "check",
            "--worktree",
            "W",
            "--files",
            "4",
            "--cross-module",
            "no",
        ],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["use"] is True
    assert "reason" in data


def test_validate_worktree_refusals(repo_worktree, tmp_path):
    main, wt = repo_worktree
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.validate_worktree(main)
    assert exc.value.reason == "main_folder"

    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.validate_worktree(plain)
    assert exc.value.reason == "not_worktree"

    subdir = wt / "sub"
    subdir.mkdir(exist_ok=True)
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.validate_worktree(subdir)
    assert exc.value.reason == "not_worktree"

    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.validate_worktree(tmp_path)
    assert exc.value.reason == "not_worktree"

    other = tmp_path / "other"
    other.mkdir()
    assert _git(other, "init", "-q").returncode == 0
    (other / "b.py").write_text("x = 1\n", encoding="utf-8")
    _commit(other)
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.validate_worktree(other)
    assert exc.value.reason == "not_this_repo"


def test_prepare_refuses_missing_tool_and_wrong_version(repo_worktree, fake_tool, plenty_resources, tmp_path, monkeypatch):
    main, wt = repo_worktree
    monkeypatch.setattr(code_map, "TOOL_DIR", tmp_path / "absent")

    def should_not_run(*args, **kwargs):
        raise AssertionError("tool must not run after a refusal")

    monkeypatch.setattr(code_map, "_run_tool", should_not_run)
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.prepare(wt)
    assert exc.value.reason == "tool_missing"

    monkeypatch.setattr(code_map, "TOOL_DIR", fake_tool)
    main_pkg = code_map.tool_layout()["main_pkg"]
    main_pkg.write_text(json.dumps({"version": "9.9.9"}), encoding="utf-8")
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.prepare(wt)
    assert exc.value.reason == "wrong_version"
    assert "1.6.7" in exc.value.message and "9.9.9" in exc.value.message

    main_pkg.write_text(json.dumps({"version": "1.6.7"}), encoding="utf-8")
    platform_pkg = code_map.tool_layout()["platform_pkg"]
    platform_pkg.write_text(json.dumps({"version": "1.6.8"}), encoding="utf-8")
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.prepare(wt)
    assert exc.value.reason == "wrong_version"


def test_prepare_refuses_low_memory_and_low_disk(repo_worktree, fake_tool, monkeypatch):
    main, wt = repo_worktree

    def should_not_run(*args, **kwargs):
        raise AssertionError("tool must not run after a refusal")

    monkeypatch.setattr(code_map, "_run_tool", should_not_run)
    monkeypatch.setattr(code_map, "available_memory_bytes", lambda: int(3 * GB) - 1)
    monkeypatch.setattr(code_map, "free_disk_bytes", lambda path: 100 * GB)
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.prepare(wt)
    assert exc.value.reason == "low_memory"

    monkeypatch.setattr(code_map, "available_memory_bytes", lambda: 3 * GB)
    monkeypatch.setattr(code_map, "free_disk_bytes", lambda path: 100 * GB)
    resources = code_map.check_resources(wt)
    assert resources["free_memory_gb"] == 3.0

    monkeypatch.setattr(code_map, "available_memory_bytes", lambda: 100 * GB)
    monkeypatch.setattr(code_map, "free_disk_bytes", lambda path: int(40 * GB) - 1)
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.prepare(wt)
    assert exc.value.reason == "low_disk"

    monkeypatch.setattr(code_map, "free_disk_bytes", lambda path: int(40 * GB))
    assert code_map.check_resources(wt)["free_disk_gb"] == 40.0


def test_prepare_and_ask_lifecycle_without_real_index(repo_worktree, fake_tool, plenty_resources, monkeypatch):
    main, wt = repo_worktree
    calls: list[list[str]] = []
    ask_stdout = "A" * 80

    def fake_run_tool(tool, tool_args, cwd, timeout_s):
        calls.append(list(tool_args))
        verb = tool_args[0]
        if verb == "init":
            index_dir = Path(cwd) / ".codegraph"
            index_dir.mkdir(parents=True, exist_ok=True)
            (index_dir / "codegraph.db").write_bytes(b"fake-index")
            return _completed(stdout="fake init ok")
        if verb == "sync":
            return _completed(stdout="fake sync ok")
        if verb == "callers":
            return _completed(stdout=ask_stdout)
        return _completed(stdout="", returncode=1, stderr="unexpected")

    monkeypatch.setattr(code_map, "_run_tool", fake_run_tool)

    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.ask(wt, "callers", "assess")
    assert exc.value.reason == "not_prepared"

    broken = code_map.prepare(wt)
    assert broken["status"] == "built"
    assert calls[0] == ["init", "--yes", str(wt)]
    assert (wt / ".codegraph" / "codegraph.db").exists()
    assert (wt / ".codegraph" / code_map.STAMP_NAME).exists()
    assert broken["index_mb"] >= 0.0

    again = code_map.prepare(wt)
    assert again["status"] == "up_to_date"
    assert len(calls) == 1

    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.prepare(wt / "sub")
    assert exc.value.reason == "not_worktree"

    (wt / "new_file.py").write_text("x = 2\n", encoding="utf-8")
    synced = code_map.prepare(wt)
    assert synced["status"] == "synced"
    assert calls[-1] == ["sync", str(wt)]

    # ask syncs first when files changed, then calls the tool.
    (wt / "a.py").write_text("def assess():\n    return 2\n", encoding="utf-8")
    calls.clear()
    result = code_map.ask(wt, "callers", "assess", file="a.py", limit=30)
    assert calls[0] == ["sync", str(wt)]
    assert calls[1][0] == "callers"
    assert "--file" in calls[1] and "a.py" in calls[1]
    assert "--json" in calls[1]
    assert result["synced"] is True
    assert result["kept_chars"] == 30
    assert result["total_chars"] == 80
    assert result["cut_chars"] == 50
    rendered = code_map.format_ask_output(result)
    lines = rendered.splitlines()
    assert lines[-1] == code_map.WARNING_LINE
    assert "kept 30 of 80 characters; 50 characters cut" in rendered
    assert result["output"] == "A" * 30

    # unchanged files: no extra sync.
    calls.clear()
    second = code_map.ask(wt, "callers", "assess", file="a.py")
    assert second["synced"] is False
    assert len(calls) == 1 and calls[0][0] == "callers"
    assert second["cut_chars"] == 0
    assert code_map.format_ask_output(second).splitlines()[-1] == code_map.WARNING_LINE

    # nonzero tool exit is reported and still ends with the warning line.
    def failing_tool(tool, tool_args, cwd, timeout_s):
        return _completed(stdout="boom", stderr="bad", returncode=3)

    monkeypatch.setattr(code_map, "_run_tool", failing_tool)
    failed = code_map.ask(wt, "query", "assess")
    assert failed["ok"] is False and failed["returncode"] == 3
    failed_text = code_map.format_ask_output(failed)
    assert "codegraph exited with code 3" in failed_text
    assert failed_text.splitlines()[-1] == code_map.WARNING_LINE

    # broken index dir without database is refused.
    (wt / ".codegraph" / "codegraph.db").unlink()
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.prepare(wt)
    assert exc.value.reason == "broken_index"
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.ask(wt, "query", "assess")
    assert exc.value.reason == "not_prepared"


def test_build_ask_args_and_cut_validation(repo_worktree):
    main, wt = repo_worktree
    p = str(wt)
    assert code_map.build_ask_args("callers", "assess", wt, file="role_router.py") == [
        "callers", "--path", p, "--json", "--file", "role_router.py", "assess",
    ]
    assert code_map.build_ask_args("impact", "snapshot", wt, file="role_router.py", depth=2) == [
        "impact", "--path", p, "--json", "--file", "role_router.py", "--depth", "2", "snapshot",
    ]
    assert code_map.build_ask_args("explore", "role_router main route", wt, max_files=6) == [
        "explore", "--path", p, "--max-files", "6", "role_router main route",
    ]
    assert code_map.build_ask_args("node", "assess", wt) == ["node", "--path", p, "assess"]
    assert code_map.build_ask_args("query", "assess", wt) == ["query", "--path", p, "--json", "assess"]

    for bad in (
        dict(command="query", text="x", depth=2),
        dict(command="callers", text="x", max_files=2),
        dict(command="query", text="x", file="a.py"),
        dict(command="impact", text="x", depth=0),
        dict(command="explore", text="  "),
        dict(command="nope", text="x"),
    ):
        with pytest.raises(code_map.CodeMapError) as exc:
            code_map.build_ask_args(bad["command"], bad["text"], wt, **{k: v for k, v in bad.items() if k not in ("command", "text")})
        assert exc.value.reason == "invalid_input"

    assert code_map.cut_output("short", 12_000) == {
        "kept": "short", "total_chars": 5, "kept_chars": 5, "cut_chars": 0,
    }
    assert code_map.cut_output("abcdef", 4) == {
        "kept": "abcd", "total_chars": 6, "kept_chars": 4, "cut_chars": 2,
    }
    with pytest.raises(code_map.CodeMapError):
        code_map.cut_output("x", 0)


def test_tool_env_flags_and_no_window(repo_worktree, monkeypatch):
    main, wt = repo_worktree
    captured: dict[str, object] = {}

    def fake_run_process(cmd, cwd, timeout_s, env=None):
        captured.update(cmd=list(cmd), cwd=cwd, timeout_s=timeout_s, env=env)
        return _completed(stdout="ok")

    original_run_process = code_map._run_process
    monkeypatch.setattr(code_map, "_run_process", fake_run_process)
    tool = {"node": Path("node.exe"), "js": Path("codegraph.js")}
    code_map._run_tool(tool, ["sync", "W"], wt, 12.5)
    assert captured["cmd"][:4] == ["node.exe", *code_map.NODE_FLAGS]
    assert captured["cmd"][-3:] == ["codegraph.js", "sync", "W"]
    assert captured["timeout_s"] == 12.5
    env = captured["env"]
    for key, value in code_map.TOOL_ENV.items():
        assert env[key] == value
    assert env["CODEGRAPH_TELEMETRY"] == "0"
    assert env["DO_NOT_TRACK"] == "1"
    assert env["CODEGRAPH_NO_UPDATE_CHECK"] == "1"
    assert env["CODEGRAPH_NO_DAEMON"] == "1"
    monkeypatch.setattr(code_map, "_run_process", original_run_process)

    sub_captured: dict[str, object] = {}

    def fake_subprocess_run(cmd, **kwargs):
        sub_captured.update(cmd=list(cmd), kwargs=kwargs)
        return _completed(stdout="git version")

    monkeypatch.setattr(code_map.subprocess, "run", fake_subprocess_run)
    code_map._run_process(["git", "--version"], wt, 5)
    assert sub_captured["kwargs"]["timeout"] == 5
    if getattr(subprocess, "CREATE_NO_WINDOW", 0):
        assert sub_captured["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW


def test_remove_path_safety(repo_worktree, tmp_path, fake_tool, plenty_resources):
    main, wt = repo_worktree
    # Main folder is refused and its .codegraph marker stays.
    main_index = main / ".codegraph"
    main_index.mkdir()
    (main_index / "marker.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.remove_index(main)
    assert exc.value.reason == "main_folder"
    assert (main_index / "marker.txt").exists()

    # Parent and subdirectory paths are refused.
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.remove_index(tmp_path)
    assert exc.value.reason == "not_worktree"
    subdir = wt / "sub"
    subdir.mkdir(exist_ok=True)
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.remove_index(subdir)
    assert exc.value.reason == "not_worktree"

    # Normal removal deletes only W/.codegraph.
    index_dir = wt / ".codegraph"
    index_dir.mkdir(exist_ok=True)
    (index_dir / "codegraph.db").write_bytes(b"db")
    (wt / "keep.txt").write_text("keep", encoding="utf-8")
    removed = code_map.remove_index(wt)
    assert removed["removed"] is True
    assert not index_dir.exists()
    assert (wt / "keep.txt").exists()
    assert code_map.remove_index(wt)["removed"] is False

    # A link/junction at .codegraph is refused and the target stays intact.
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "important.txt"
    marker.write_text("do not delete", encoding="utf-8")
    link = wt / ".codegraph"
    if _make_junction_or_symlink(link, outside):
        try:
            with pytest.raises(code_map.CodeMapError) as exc:
                code_map.remove_index(wt)
            assert exc.value.reason == "unsafe_path"
            assert marker.exists()
            assert link.exists()
        finally:
            _remove_link(link)
    assert not link.exists()

    # prepare also refuses a link at .codegraph.
    if _make_junction_or_symlink(link, outside):
        try:
            with pytest.raises(code_map.CodeMapError) as exc:
                code_map.prepare(wt)
            assert exc.value.reason == "unsafe_path"
        finally:
            _remove_link(link)


def test_cli_refusals_are_json_or_end_with_warning_line():
    main_path = code_map.MAIN_REPO
    if not main_path.exists():
        pytest.skip("main checkout path is absent on this machine")
    prep = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "prepare", "--worktree", str(main_path)],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert prep.returncode == 2
    data = json.loads(prep.stdout)
    assert data["ok"] is False
    assert data["error"] == "refused"
    assert data["reason"] == "main_folder"

    ask = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "ask", "--worktree", str(main_path), "query", "assess"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert ask.returncode == 2
    assert ask.stdout.splitlines()[-1] == code_map.WARNING_LINE

    # Non-ASCII text in a refusal message must not crash a cp1252 pipe.
    unicode_path = main_path.parent / "caf\u00e9-worktree-missing"
    non_ascii = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "ask", "--worktree", str(unicode_path), "query", "assess"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert non_ascii.returncode == 2
    assert "caf\u00e9" in non_ascii.stdout or "caf\u00e9" in non_ascii.stderr
    assert non_ascii.stdout.splitlines()[-1] == code_map.WARNING_LINE


def test_registered_worktree_required_for_all_commands(repo_worktree, tmp_path, fake_tool, plenty_resources, monkeypatch):
    main, wt = repo_worktree
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / ".git").write_text((wt / ".git").read_text(encoding="utf-8"), encoding="utf-8")
    # git sees scratch as a top-level worktree sharing this repo's common dir;
    # only the registered worktree list can reject it.
    assert _git(scratch, "rev-parse", "--show-toplevel").returncode == 0
    index_dir = scratch / ".codegraph"
    index_dir.mkdir()
    marker = index_dir / "keep.txt"
    marker.write_text("keep", encoding="utf-8")

    calls: list[list[str]] = []

    def should_not_run(tool, tool_args, cwd, timeout_s):
        calls.append(list(tool_args))
        return _completed(stdout="should not run")

    monkeypatch.setattr(code_map, "_run_tool", should_not_run)

    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.validate_worktree(scratch)
    assert exc.value.reason == "not_worktree"
    for call in (
        lambda: code_map.prepare(scratch),
        lambda: code_map.ask(scratch, "query", "assess"),
        lambda: code_map.remove_index(scratch),
    ):
        with pytest.raises(code_map.CodeMapError) as exc:
            call()
        assert exc.value.reason == "not_worktree"
    assert calls == []
    assert marker.exists()


def test_link_or_junction_on_way_to_index_refused(repo_worktree, tmp_path, fake_tool, plenty_resources, monkeypatch):
    main, wt = repo_worktree
    calls: list[list[str]] = []

    def fake_run_tool(tool, tool_args, cwd, timeout_s):
        calls.append(list(tool_args))
        return _completed(stdout="should not run")

    monkeypatch.setattr(code_map, "_run_tool", fake_run_tool)

    # Junction passed in place of W: realpath differs from the supplied path.
    alias = tmp_path / "alias_wt"
    created = _make_junction_or_symlink(alias, wt)
    if created:
        try:
            with pytest.raises(code_map.CodeMapError) as exc:
                code_map.validate_worktree(alias)
            assert exc.value.reason == "unsafe_path"
            with pytest.raises(code_map.CodeMapError) as exc:
                code_map.prepare(alias)
            assert exc.value.reason == "unsafe_path"
        finally:
            _remove_link(alias)

    # Real junction at .codegraph pointing to an outside directory with a DB.
    outside = tmp_path / "outside_index"
    outside.mkdir()
    outside_db = outside / "codegraph.db"
    outside_db.write_bytes(b"outside")
    link = wt / ".codegraph"
    if _make_junction_or_symlink(link, outside):
        try:
            for call in (
                lambda: code_map.validate_worktree(wt),
                lambda: code_map.prepare(wt),
                lambda: code_map.ask(wt, "query", "assess"),
                lambda: code_map.remove_index(wt),
            ):
                with pytest.raises(code_map.CodeMapError) as exc:
                    call()
                assert exc.value.reason == "unsafe_path"
            assert calls == []
            assert not (outside / code_map.STAMP_NAME).exists()
            assert outside_db.exists()
            assert link.exists()
        finally:
            _remove_link(link)

    # Junction on the DB or stamp themselves is refused before access too.
    for child_name in ("codegraph.db", code_map.STAMP_NAME):
        index_dir = wt / ".codegraph"
        if index_dir.exists():
            code_map.remove_index(wt)
        index_dir.mkdir()
        target = tmp_path / f"outside_{child_name.replace('.', '_')}"
        target.mkdir()
        child_link = index_dir / child_name
        if _make_junction_or_symlink(child_link, target):
            try:
                for call in (
                    lambda: code_map.validate_worktree(wt),
                    lambda: code_map.prepare(wt),
                    lambda: code_map.ask(wt, "query", "assess"),
                    lambda: code_map.remove_index(wt),
                ):
                    with pytest.raises(code_map.CodeMapError) as exc:
                        call()
                    assert exc.value.reason == "unsafe_path"
                assert calls == []
            finally:
                _remove_link(child_link)
        if index_dir.exists():
            code_map.remove_index(wt)


def test_link_detection_by_isjunction_or_realpath(repo_worktree, monkeypatch):
    main, wt = repo_worktree
    index_dir = wt / ".codegraph"
    monkeypatch.setattr(
        code_map,
        "_is_link_like",
        lambda p: code_map._same_path(Path(p), index_dir),
    )
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.validate_worktree(wt)
    assert exc.value.reason == "unsafe_path"

    monkeypatch.setattr(code_map, "_is_link_like", lambda p: False)
    monkeypatch.setattr(
        code_map,
        "_realpath_differs",
        lambda p: code_map._same_path(Path(p), index_dir),
    )
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.validate_worktree(wt)
    assert exc.value.reason == "unsafe_path"


def test_freshness_syncs_on_edit_revert_delete_new_and_git_error(repo_worktree, tmp_path, fake_tool, plenty_resources, monkeypatch):
    main, wt = repo_worktree
    if (wt / ".codegraph").exists():
        code_map.remove_index(wt)
    calls: list[list[str]] = []

    def fake_run_tool(tool, tool_args, cwd, timeout_s):
        calls.append(list(tool_args))
        verb = tool_args[0]
        if verb == "init":
            index_dir = Path(cwd) / ".codegraph"
            index_dir.mkdir(parents=True, exist_ok=True)
            (index_dir / "codegraph.db").write_bytes(b"fake-index")
            return _completed(stdout="fake init ok")
        if verb == "sync":
            return _completed(stdout="fake sync ok")
        if verb == "query":
            return _completed(stdout="answer")
        return _completed(stdout="unexpected", returncode=1, stderr="unexpected")

    monkeypatch.setattr(code_map, "_run_tool", fake_run_tool)
    a = wt / "a.py"
    original = a.read_text(encoding="utf-8") if a.exists() else "def assess():\n    return 1\n"
    a.write_text(original, encoding="utf-8")

    first = code_map.prepare(wt)
    assert first["status"] == "built"

    # Second edit keeps the same git status (" M a.py") but changes size or mtime.
    edited = original.replace("assess", "assess2")
    a.write_text(edited, encoding="utf-8")
    assert code_map.prepare(wt)["status"] == "synced"
    calls.clear()
    a.write_text(edited.replace("assess2", "assess3"), encoding="utf-8")
    second = code_map.ask(wt, "query", "assess3")
    assert second["synced"] is True
    assert calls[0] == ["sync", str(wt)]

    # Revert after a sync changes mtime_ns even though status can look unchanged.
    calls.clear()
    a.write_text(edited, encoding="utf-8")
    assert code_map.prepare(wt)["status"] == "synced"
    calls.clear()
    assert code_map.ask(wt, "query", "assess3")["synced"] is False
    a.write_text(original, encoding="utf-8")
    calls.clear()
    reverted = code_map.ask(wt, "query", "assess")
    assert reverted["synced"] is True
    assert calls[0] == ["sync", str(wt)]

    # A new untracked file and a deleted file each force a sync.
    new_file = wt / "new_untracked.py"
    new_file.write_text("x = 2\n", encoding="utf-8")
    calls.clear()
    assert code_map.ask(wt, "query", "x")["synced"] is True
    assert calls[0] == ["sync", str(wt)]
    new_file.unlink()
    calls.clear()
    assert code_map.ask(wt, "query", "x")["synced"] is True
    assert calls[0] == ["sync", str(wt)]
    a.unlink()
    calls.clear()
    assert code_map.ask(wt, "query", "x")["synced"] is True
    assert calls[0] == ["sync", str(wt)]

    # A missing or corrupt stamp proves nothing: rebuild from nothing.
    stamp = wt / ".codegraph" / code_map.STAMP_NAME
    stamp.write_text("{broken", encoding="utf-8")
    calls.clear()
    assert code_map.ask(wt, "query", "x")["synced"] is True
    assert calls[0] == ["init", "--yes", str(wt)]
    stamp.unlink()
    calls.clear()
    assert code_map.ask(wt, "query", "x")["synced"] is True
    assert calls[0] == ["init", "--yes", str(wt)]

    # An edit of equal length with its time restored: the tool's sync cannot see it.
    a.write_text(original, encoding="utf-8")
    code_map.ask(wt, "query", "x")
    before = a.stat()
    a.write_text(original.replace("assess", "asseSS"), encoding="utf-8")
    os.utime(a, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = a.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    calls.clear()
    assert code_map.ask(wt, "query", "x")["synced"] is True
    assert calls[0] == ["init", "--yes", str(wt)]
    calls.clear()
    assert code_map.ask(wt, "query", "x")["synced"] is False

    # A hard-linked stamp or database shares its bytes with another file: refuse, touch nothing.
    for name in (code_map.STAMP_NAME, "codegraph.db"):
        outside = tmp_path / f"outside_{name}"
        outside.write_bytes(b"keep me")
        inside = wt / ".codegraph" / name
        kept = inside.read_bytes()
        inside.unlink()
        os.link(outside, inside)
        calls.clear()
        for act in (lambda: code_map.ask(wt, "query", "x"), lambda: code_map.prepare(wt)):
            with pytest.raises(code_map.CodeMapError) as exc:
                act()
            assert exc.value.reason == "unsafe_path"
        assert calls == [] and outside.read_bytes() == b"keep me"
        inside.unlink()
        inside.write_bytes(kept)

    # Git errors fail closed instead of reporting fresh.
    real_git = code_map._git

    def failing_git(cwd, *args):
        if args and args[0] == "ls-files":
            return _completed(stderr="fatal: ls-files failed", returncode=128)
        return real_git(cwd, *args)

    monkeypatch.setattr(code_map, "_git", failing_git)
    calls.clear()
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.ask(wt, "query", "x")
    assert exc.value.reason == "git_failed"
    assert calls == []
    with pytest.raises(code_map.CodeMapError) as exc:
        code_map.index_action(wt)
    assert exc.value.reason == "git_failed"
    a.write_text(original, encoding="utf-8")


def test_codegraph_dir_is_gitignored():
    gitignore = (REPO / ".gitignore").read_text(encoding="utf-8")
    assert ".codegraph/" in gitignore
    proc = subprocess.run(
        ["git", "-C", str(REPO), "check-ignore", "-q", ".codegraph/codegraph.db"],
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0
