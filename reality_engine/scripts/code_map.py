"""Selective CodeGraph code map for complex coding jobs only.

Use the code map when a job crosses modules or expects 3 or more files to be
changed. On the 23 December 2026 trial (see
``D:/RealityEngine/controller/rnd/codegraph_test.md``, section 5) CodeGraph
saved 45-51% of total tokens on the two larger tasks (T5 -45%, T4 -51%) and
cost 59-64% MORE on the two tiny edits (T1 +64%, T2 +59%). Small, local jobs
must skip it.

Commands (standard library only; ``check``, ``prepare`` and ``remove`` print
JSON, ``ask`` prints the tool output cut to a limit followed by the cut note
and the mandatory warning line):
  check   --worktree W --files N --cross-module yes|no
  prepare --worktree W
  ask     --worktree W explore|callers|impact|node|query TEXT
  remove  --worktree W

The pinned ``@colbymchenry/codegraph`` 1.6.7 install lives in
``D:/RealityEngine/tools/codegraph-1.6.7``. No npm install, installer, PATH
change, harness or MCP setting, daemon or watcher is used. ``.codegraph/`` is
never committed (root ``.gitignore``).
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Sequence

MAIN_REPO = Path("C:/Users/user1/Downloads/Info_Diffusion_Model")
TOOL_DIR = Path("D:/RealityEngine/tools/codegraph-1.6.7")
EXPECTED_TOOL_VERSION = "1.6.7"
WARNING_LINE = "dynamic calls and SQL table writers can be missing: confirm with git grep"

# Every threshold in one place. The file count is the gate between tiny edits
# and multi-file work; the rest are safety caps and timeouts.
THRESHOLDS: dict[str, float | int] = {
    "min_change_files": 3,
    "min_free_memory_gb": 3.0,
    "min_free_disk_gb": 40.0,
    "default_max_chars": 12_000,
    "init_timeout_s": 600,
    "sync_timeout_s": 300,
    "ask_timeout_s": 120,
    "git_timeout_s": 30,
}

TOOL_ENV: dict[str, str] = {
    "CODEGRAPH_TELEMETRY": "0",
    "DO_NOT_TRACK": "1",
    "CODEGRAPH_NO_UPDATE_CHECK": "1",
    "CODEGRAPH_NO_DAEMON": "1",
}
NODE_FLAGS: list[str] = [
    "--liftoff-only",
    "--disable-warning=ExperimentalWarning",
    "--max-semi-space-size=16",
]
PKG_REL = Path("node_modules/@colbymchenry/codegraph/package.json")
PLATFORM_PKG_REL = Path("node_modules/@colbymchenry/codegraph-win32-x64/package.json")
NODE_REL = Path("node_modules/@colbymchenry/codegraph-win32-x64/node.exe")
JS_REL = Path("node_modules/@colbymchenry/codegraph-win32-x64/lib/dist/bin/codegraph.js")
STAMP_NAME = ".code_map_state.json"


class CodeMapError(Exception):
    """A refusal or failure with a stable machine-readable reason."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _same_path(left: Path, right: Path) -> bool:
    a = os.path.normcase(os.path.normpath(str(left)))
    b = os.path.normcase(os.path.normpath(str(right)))
    return a == b


def _run_process(
    cmd: Sequence[str],
    cwd: Path,
    timeout_s: float,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout_s,
        "env": env,
    }
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if flags:
        kwargs["creationflags"] = flags
    return subprocess.run(list(cmd), **kwargs)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    timeout_s = float(THRESHOLDS["git_timeout_s"])
    try:
        return _run_process(["git", "-C", str(cwd), *args], cwd, timeout_s)
    except subprocess.TimeoutExpired as exc:
        raise CodeMapError("timeout", f"git {args[0] if args else ''} exceeded {timeout_s:g}s") from exc
    except OSError as exc:
        raise CodeMapError("git_failed", f"cannot start git: {exc}") from exc


def _resolve_from(base: Path, raw_value: str) -> Path:
    raw = Path(raw_value)
    if not raw.is_absolute():
        raw = base / raw
    return raw.resolve()


def _git_path(cwd: Path, proc: subprocess.CompletedProcess[str]) -> Path:
    if proc.returncode != 0 or not proc.stdout.strip():
        detail = (proc.stderr or "").strip()[:200]
        raise CodeMapError("not_worktree", f"git rev-parse failed in {cwd}: {detail}")
    return _resolve_from(cwd, proc.stdout.strip().splitlines()[-1].strip())


def _is_link_like(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if hasattr(path, "is_junction"):
        try:
            if path.is_junction():
                return True
        except OSError:
            pass
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _realpath_differs(path: Path) -> bool:
    try:
        real = os.path.realpath(str(path))
    except OSError:
        return True
    absolute = os.path.abspath(str(path))
    return os.path.normcase(os.path.normpath(real)) != os.path.normcase(os.path.normpath(absolute))


def _assert_no_links_on_way(root: Path, target: Path) -> None:
    """Refuse a link or junction at target or any component below root."""
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise CodeMapError("unsafe_path", f"{target} is outside {root}") from exc
    current = root
    for part in relative.parts:
        current = current / part
        if _is_link_like(current):
            raise CodeMapError("unsafe_path", f"refusing link or junction: {current}")
        if _realpath_differs(current):
            raise CodeMapError("unsafe_path", f"refusing linked path: {current}")


def _assert_not_hard_linked(target: Path) -> None:
    """Refuse an index file that shares its bytes with another name (NTFS hard link)."""
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CodeMapError("unsafe_path", f"cannot stat {target}: {exc}") from exc
    if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
        raise CodeMapError("unsafe_path", f"refusing hard-linked file: {target}")


def _assert_safe_index_paths(root: Path) -> None:
    for target in (_index_dir(root), _db_path(root), _stamp_path(root)):
        _assert_no_links_on_way(root, target)
        _assert_not_hard_linked(target)


def _main_worktrees(main: Path) -> list[Path]:
    proc = _git(main, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        raise CodeMapError("git_failed", f"git worktree list failed in {main}: {_tail(proc)}")
    worktrees: list[Path] = []
    for line in proc.stdout.splitlines():
        if line.startswith("worktree "):
            value = line[len("worktree "):].strip()
            if value:
                worktrees.append(_resolve_from(main, value))
    if not worktrees:
        raise CodeMapError("git_failed", f"git worktree list returned no worktrees in {main}")
    return worktrees


def check_gate(worktree: str | Path, files: int, cross_module: bool) -> dict[str, Any]:
    """Return {"ok", "worktree", "use", "reason"} for the CodeGraph gate."""
    if files < 0:
        raise CodeMapError("invalid_input", "--files must be zero or more")
    min_files = int(THRESHOLDS["min_change_files"])
    enough_files = files >= min_files
    use = bool(cross_module or enough_files)
    if use:
        parts = []
        if cross_module:
            parts.append("crosses modules")
        if enough_files:
            parts.append(f"expects {files} files (threshold {min_files})")
        reason = (
            "use: "
            + " and ".join(parts)
            + "; the trial saved 45-51% on the two larger tasks"
        )
    else:
        reason = (
            f"skip: single module and expects {files} files, below {min_files}; "
            "the trial cost 59-64% MORE on the two tiny edits"
        )
    return {"ok": True, "worktree": str(worktree), "use": use, "reason": reason}


def validate_worktree(worktree: str | Path) -> Path:
    """The one path check for prepare, ask and remove.

    The resolved path must be listed by `git worktree list --porcelain` of this
    repository and must not be the main folder. Every link or junction from W
    down to W/.codegraph (directory, DB and stamp) is refused before any access.
    """
    raw = Path(worktree)
    try:
        root = raw.resolve(strict=True)
    except OSError as exc:
        raise CodeMapError("not_worktree", f"worktree path does not exist: {raw}") from exc
    if not root.is_dir():
        raise CodeMapError("not_worktree", f"worktree path is not a directory: {root}")
    try:
        main = MAIN_REPO.resolve(strict=True)
    except OSError:
        main = MAIN_REPO
    if _same_path(root, main):
        raise CodeMapError("main_folder", "refusing the main folder; use your own linked worktree")
    listed = _main_worktrees(main)
    if _same_path(root, listed[0]):
        raise CodeMapError("main_folder", "refusing the main folder; use your own linked worktree")
    info_proc = _git(
        root,
        "rev-parse",
        "--is-inside-work-tree",
        "--show-toplevel",
        "--git-common-dir",
        "--git-dir",
    )
    info = [line.strip() for line in info_proc.stdout.splitlines() if line.strip()]
    if info_proc.returncode != 0 or len(info) < 4 or info[0] != "true":
        raise CodeMapError("not_worktree", f"not a git worktree: {root}")
    top = _resolve_from(root, info[1])
    if not _same_path(top, root):
        raise CodeMapError("not_worktree", f"not the top level of a git worktree: {root}")
    common = _resolve_from(root, info[2])
    main_common = _git_path(main, _git(main, "rev-parse", "--git-common-dir"))
    if not _same_path(common, main_common):
        raise CodeMapError("not_this_repo", f"not a git worktree of {main}: {root}")
    gitdir = _resolve_from(root, info[3])
    if _same_path(gitdir, common):
        raise CodeMapError("main_folder", f"refusing the main checkout: {root}")
    if not any(_same_path(root, registered) for registered in listed):
        raise CodeMapError("not_worktree", f"not a registered linked worktree of {main}: {root}")
    if _is_link_like(raw) or _realpath_differs(raw):
        raise CodeMapError("unsafe_path", f"refusing worktree path through a link or junction: {raw}")
    _assert_safe_index_paths(root)
    return root


def tool_layout() -> dict[str, Path]:
    return {
        "dir": TOOL_DIR,
        "main_pkg": TOOL_DIR / PKG_REL,
        "platform_pkg": TOOL_DIR / PLATFORM_PKG_REL,
        "node": TOOL_DIR / NODE_REL,
        "js": TOOL_DIR / JS_REL,
    }


def _read_package_version(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CodeMapError("tool_missing", f"cannot read {path}: {exc}") from exc
    version = data.get("version") if isinstance(data, dict) else None
    if not isinstance(version, str) or not version:
        raise CodeMapError("wrong_version", f"no version in {path}")
    return version


def check_tool() -> dict[str, Any]:
    """Verify the pinned CodeGraph install and return its node/js paths."""
    layout = tool_layout()
    for key in ("main_pkg", "platform_pkg", "node", "js"):
        if not layout[key].exists():
            raise CodeMapError("tool_missing", f"pinned CodeGraph install incomplete: missing {layout[key]}")
    versions = {
        "main": _read_package_version(layout["main_pkg"]),
        "platform": _read_package_version(layout["platform_pkg"]),
    }
    if any(v != EXPECTED_TOOL_VERSION for v in versions.values()):
        raise CodeMapError(
            "wrong_version",
            f"CodeGraph version must be {EXPECTED_TOOL_VERSION}, found {versions}",
        )
    return {"node": layout["node"], "js": layout["js"], "version": EXPECTED_TOOL_VERSION}


def available_memory_bytes() -> int:
    """Free physical memory in bytes (Windows GlobalMemoryStatusEx)."""
    if os.name == "nt":
        from ctypes import wintypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
        kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL
        if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise CodeMapError("memory_unreadable", "GlobalMemoryStatusEx failed")
        return int(status.ullAvailPhys)
    try:
        return int(os.sysconf("SC_AVPHYS_PAGES")) * int(os.sysconf("SC_PAGE_SIZE"))
    except (ValueError, OSError, AttributeError) as exc:
        raise CodeMapError("memory_unreadable", "cannot read free memory on this platform") from exc


def free_disk_bytes(path: Path) -> int:
    return int(shutil.disk_usage(str(path)).free)


def check_resources(worktree: Path) -> dict[str, float]:
    """Refuse below 3 GB free memory or 40 GB free disk."""
    memory_gb = available_memory_bytes() / (1024 ** 3)
    memory_min = float(THRESHOLDS["min_free_memory_gb"])
    if memory_gb < memory_min:
        raise CodeMapError("low_memory", f"free memory {memory_gb:.2f} GB is below the {memory_min:g} GB minimum")
    disk_gb = free_disk_bytes(worktree) / (1024 ** 3)
    disk_min = float(THRESHOLDS["min_free_disk_gb"])
    if disk_gb < disk_min:
        raise CodeMapError("low_disk", f"free disk {disk_gb:.2f} GB is below the {disk_min:g} GB minimum")
    return {"free_memory_gb": round(memory_gb, 2), "free_disk_gb": round(disk_gb, 2)}


def _run_tool(
    tool: dict[str, Any],
    tool_args: Sequence[str],
    cwd: Path,
    timeout_s: float,
) -> subprocess.CompletedProcess[str]:
    cmd = [str(tool["node"]), *NODE_FLAGS, str(tool["js"]), *tool_args]
    env = dict(os.environ)
    env.update(TOOL_ENV)
    try:
        return _run_process(cmd, cwd, timeout_s, env=env)
    except subprocess.TimeoutExpired as exc:
        label = tool_args[0] if tool_args else "call"
        raise CodeMapError("timeout", f"codegraph {label} exceeded {timeout_s:g}s") from exc
    except OSError as exc:
        raise CodeMapError("tool_failed", f"cannot start codegraph: {exc}") from exc


def _tail(proc: subprocess.CompletedProcess[str], size: int = 800) -> str:
    text = proc.stdout or ""
    if proc.stderr:
        text = text + ("\n" if text and not text.endswith("\n") else "") + proc.stderr
    return text.strip()[-size:]


def _index_dir(worktree: Path) -> Path:
    return worktree / ".codegraph"


def _db_path(worktree: Path) -> Path:
    return _index_dir(worktree) / "codegraph.db"


def _stamp_path(worktree: Path) -> Path:
    return _index_dir(worktree) / STAMP_NAME


def _content_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def git_state(worktree: Path) -> dict[str, Any]:
    """HEAD plus size, mtime_ns and content hash of every tracked and untracked source file.

    Git status alone is not enough: two different edits to one file both read
    " M a.py". Size and time alone are not enough either: an edit of equal
    length with its time restored looks unchanged. Git errors fail closed.
    """
    head_proc = _git(worktree, "rev-parse", "HEAD")
    if head_proc.returncode != 0:
        raise CodeMapError("git_failed", f"git rev-parse HEAD failed in {worktree}: {_tail(head_proc)}")
    head = head_proc.stdout.strip()
    files_proc = _git(worktree, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if files_proc.returncode != 0:
        raise CodeMapError("git_failed", f"git ls-files failed in {worktree}: {_tail(files_proc)}")
    paths: set[str] = set()
    for rel in files_proc.stdout.split("\0"):
        if not rel:
            continue
        if rel == ".codegraph" or rel.startswith(".codegraph/"):
            continue
        paths.add(rel)
    entries: dict[str, list[Any]] = {}
    for rel in sorted(paths):
        full = worktree / rel
        try:
            st = os.lstat(full)
        except FileNotFoundError:
            entries[rel] = ["missing"]
        except OSError as exc:
            raise CodeMapError("stat_failed", f"cannot stat {full}: {exc}") from exc
        else:
            if stat.S_ISREG(st.st_mode):
                try:
                    content = _content_hash(full)
                except OSError as exc:
                    raise CodeMapError("stat_failed", f"cannot read {full}: {exc}") from exc
            else:
                content = "not_a_file"
            entries[rel] = [int(st.st_size), int(st.st_mtime_ns), content]
    return {"head": head, "files": entries}


def _read_stamp(worktree: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(_stamp_path(worktree).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("tool_version") != EXPECTED_TOOL_VERSION:
        return None
    value = data.get("git_state")
    if not isinstance(value, dict) or not isinstance(value.get("files"), dict):
        return None
    return value


def _write_stamp(worktree: Path, state: dict[str, Any]) -> None:
    """Write a fresh file and swap it in, so no existing file is ever written through."""
    path = _stamp_path(worktree)
    fresh = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"git_state": state, "tool_version": EXPECTED_TOOL_VERSION}
        with open(fresh, "x", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, separators=(",", ":")) + "\n")
        os.replace(fresh, path)
    except OSError as exc:
        raise CodeMapError("stamp_failed", f"cannot write {path}: {exc}") from exc


def index_action(worktree: Path) -> str:
    """"none", "sync" or "rebuild" for an existing index.

    CodeGraph's own sync compares size and time, so it cannot see an edit that
    keeps both. Such an edit, or a stamp that proves nothing, needs a rebuild.
    """
    recorded = _read_stamp(worktree)
    if recorded is None:
        return "rebuild"
    current = git_state(worktree)
    if current == recorded:
        return "none"
    before = recorded["files"]
    for rel, now in current["files"].items():
        old = before.get(rel)
        if isinstance(old, list) and len(old) == 3 and len(now) == 3 and old[:2] == now[:2] and old[2] != now[2]:
            return "rebuild"
    return "sync"


def refresh_index(worktree: Path, tool: dict[str, Any], action: str) -> dict[str, Any]:
    if action == "rebuild":
        remove_index(worktree)
        return init_index(worktree, tool)
    return sync_index(worktree, tool)


def _index_size_mb(worktree: Path) -> float:
    total = 0
    index_dir = _index_dir(worktree)
    if index_dir.exists():
        for path in index_dir.rglob("*"):
            if path.is_file():
                try:
                    total += path.stat().st_size
                except OSError:
                    pass
    return round(total / (1024 * 1024), 1)


def init_index(worktree: Path, tool: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic()
    state_before = git_state(worktree)
    proc = _run_tool(tool, ["init", "--yes", str(worktree)], worktree, float(THRESHOLDS["init_timeout_s"]))
    elapsed = round(time.monotonic() - started, 2)
    if proc.returncode != 0:
        raise CodeMapError("init_failed", f"codegraph init exited {proc.returncode}: {_tail(proc)}")
    if not _db_path(worktree).exists():
        raise CodeMapError("init_incomplete", f"codegraph init finished without {_db_path(worktree)}")
    _write_stamp(worktree, state_before)
    return {"seconds": elapsed, "output": _tail(proc)}


def sync_index(worktree: Path, tool: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic()
    state_before = git_state(worktree)
    proc = _run_tool(tool, ["sync", str(worktree)], worktree, float(THRESHOLDS["sync_timeout_s"]))
    elapsed = round(time.monotonic() - started, 2)
    if proc.returncode != 0:
        raise CodeMapError("sync_failed", f"codegraph sync exited {proc.returncode}: {_tail(proc)}")
    if not _db_path(worktree).exists():
        raise CodeMapError("sync_failed", "codegraph sync left no index database")
    _write_stamp(worktree, state_before)
    return {"seconds": elapsed, "output": _tail(proc)}


def prepare(worktree: str | Path) -> dict[str, Any]:
    """Build or sync worktree/.codegraph after all safety refusals."""
    root = validate_worktree(worktree)
    tool = check_tool()
    resources = check_resources(root)
    index_dir = _index_dir(root)
    db = _db_path(root)
    if index_dir.exists() or index_dir.is_symlink():
        if _is_link_like(index_dir):
            raise CodeMapError("unsafe_path", f"refusing to build: {index_dir} is a link or junction")
        if db.exists():
            action = index_action(root)
            if action != "none":
                done = refresh_index(root, tool, action)
                return {
                    "ok": True,
                    "action": "prepare",
                    "worktree": str(root),
                    "status": "rebuilt" if action == "rebuild" else "synced",
                    "seconds": done["seconds"],
                    "index_mb": _index_size_mb(root),
                    "resources": resources,
                    "output": done["output"],
                }
            return {
                "ok": True,
                "action": "prepare",
                "worktree": str(root),
                "status": "up_to_date",
                "seconds": 0.0,
                "index_mb": _index_size_mb(root),
                "resources": resources,
            }
        raise CodeMapError(
            "broken_index",
            f"{index_dir} exists without codegraph.db; run remove then prepare",
        )
    done = init_index(root, tool)
    return {
        "ok": True,
        "action": "prepare",
        "worktree": str(root),
        "status": "built",
        "seconds": done["seconds"],
        "index_mb": _index_size_mb(root),
        "resources": resources,
        "output": done["output"],
    }


def build_ask_args(
    command: str,
    text: str,
    worktree: Path,
    *,
    file: str | None = None,
    depth: int | None = None,
    max_files: int | None = None,
) -> list[str]:
    """Map the ask command onto the CodeGraph CLI arguments."""
    if command not in ("explore", "callers", "impact", "node", "query"):
        raise CodeMapError("invalid_input", f"unknown ask command: {command}")
    if not text or not text.strip():
        raise CodeMapError("invalid_input", "TEXT must not be empty")
    if max_files is not None and command != "explore":
        raise CodeMapError("invalid_input", "--max-files is only valid for explore")
    if max_files is not None and max_files < 1:
        raise CodeMapError("invalid_input", "--max-files must be 1 or more")
    if depth is not None and command != "impact":
        raise CodeMapError("invalid_input", "--depth is only valid for impact")
    if depth is not None and depth < 1:
        raise CodeMapError("invalid_input", "--depth must be 1 or more")
    if file is not None and command not in ("callers", "impact", "node"):
        raise CodeMapError("invalid_input", f"--file is not valid for {command}")
    path = str(worktree)
    if command == "explore":
        args = ["explore", "--path", path]
        if max_files is not None:
            args += ["--max-files", str(max_files)]
        args.append(text)
    elif command == "callers":
        args = ["callers", "--path", path, "--json"]
        if file:
            args += ["--file", file]
        args.append(text)
    elif command == "impact":
        args = ["impact", "--path", path, "--json"]
        if file:
            args += ["--file", file]
        if depth is not None:
            args += ["--depth", str(depth)]
        args.append(text)
    elif command == "node":
        args = ["node", "--path", path]
        if file:
            args += ["--file", file]
        args.append(text)
    else:
        args = ["query", "--path", path, "--json"]
        args.append(text)
    return args


def cut_output(text: str, limit: int) -> dict[str, Any]:
    """Keep at most limit characters and report how much was cut."""
    if limit < 1:
        raise CodeMapError("invalid_input", "--limit must be 1 or more")
    total = len(text)
    if total <= limit:
        return {"kept": text, "total_chars": total, "kept_chars": total, "cut_chars": 0}
    return {
        "kept": text[:limit],
        "total_chars": total,
        "kept_chars": limit,
        "cut_chars": total - limit,
    }


def ask(
    worktree: str | Path,
    command: str,
    text: str,
    *,
    limit: int | None = None,
    file: str | None = None,
    depth: int | None = None,
    max_files: int | None = None,
) -> dict[str, Any]:
    """Query the prepared worktree index, syncing first if files changed."""
    root = validate_worktree(worktree)
    tool = check_tool()
    if not _db_path(root).exists():
        raise CodeMapError("not_prepared", f"no .codegraph index in {root}; run prepare first")
    synced = False
    action = index_action(root)
    if action != "none":
        refresh_index(root, tool, action)
        synced = True
    tool_args = build_ask_args(
        command,
        text,
        root,
        file=file,
        depth=depth,
        max_files=max_files,
    )
    proc = _run_tool(tool, tool_args, root, float(THRESHOLDS["ask_timeout_s"]))
    combined = proc.stdout or ""
    if proc.stderr:
        separator = "\n" if combined and not combined.endswith("\n") else ""
        combined = combined + separator + proc.stderr
    limit_chars = int(THRESHOLDS["default_max_chars"]) if limit is None else int(limit)
    cut = cut_output(combined, limit_chars)
    return {
        "ok": proc.returncode == 0,
        "action": "ask",
        "worktree": str(root),
        "command": command,
        "synced": synced,
        "returncode": proc.returncode,
        "output": cut["kept"],
        "total_chars": cut["total_chars"],
        "kept_chars": cut["kept_chars"],
        "cut_chars": cut["cut_chars"],
        "warning": WARNING_LINE,
    }


def format_ask_output(result: dict[str, Any]) -> str:
    """Render ask result: optional sync note, cut output, cut note, warning line."""
    chunks: list[str] = []
    if result.get("synced"):
        chunks.append("[code_map] synced changed files before query")
    chunks.append(str(result.get("output", "")))
    cut_chars = int(result.get("cut_chars", 0))
    if cut_chars:
        chunks.append(
            "[code_map] output cut: kept "
            f"{result['kept_chars']} of {result['total_chars']} characters; "
            f"{cut_chars} characters cut"
        )
    returncode = int(result.get("returncode", 0))
    if returncode != 0:
        chunks.append(f"[code_map] codegraph exited with code {returncode}")
    chunks.append(WARNING_LINE)
    return "\n".join(chunks)


def remove_index(worktree: str | Path) -> dict[str, Any]:
    """Delete only worktree/.codegraph after path and link checks."""
    root = validate_worktree(worktree)
    target = _index_dir(root)
    if not target.exists() and not target.is_symlink():
        return {
            "ok": True,
            "action": "remove",
            "worktree": str(root),
            "removed": False,
            "reason": "not_present",
        }
    if _is_link_like(target):
        raise CodeMapError("unsafe_path", f"refusing to remove link or junction: {target}")
    try:
        resolved = target.resolve(strict=True)
    except OSError as exc:
        raise CodeMapError("unsafe_path", f"cannot resolve {target}: {exc}") from exc
    root_resolved = root.resolve(strict=True)
    if resolved.parent != root_resolved or resolved.name != ".codegraph":
        raise CodeMapError("unsafe_path", f"refusing to remove path outside worktree: {resolved}")
    if not resolved.is_dir():
        raise CodeMapError("unsafe_path", f"refusing to remove non-directory: {resolved}")
    if _is_link_like(target):
        raise CodeMapError("unsafe_path", f"refusing to remove link or junction: {target}")
    try:
        shutil.rmtree(resolved)
    except OSError as exc:
        raise CodeMapError("remove_failed", f"cannot remove {resolved}: {exc}") from exc
    return {
        "ok": True,
        "action": "remove",
        "worktree": str(root_resolved),
        "removed": True,
        "path": str(resolved),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="code_map.py", description="Selective CodeGraph code map for complex jobs.")
    sub = parser.add_subparsers(dest="action", required=True)

    check = sub.add_parser("check", help="decide whether CodeGraph is worth it for a job")
    check.add_argument("--worktree", required=True)
    check.add_argument("--files", type=int, required=True)
    check.add_argument("--cross-module", choices=["yes", "no"], required=True)

    prep = sub.add_parser("prepare", help="build or sync W/.codegraph")
    prep.add_argument("--worktree", required=True)

    ask_parser = sub.add_parser("ask", help="query the worktree code map")
    ask_parser.add_argument("--worktree", required=True)
    ask_parser.add_argument("--limit", type=int, default=int(THRESHOLDS["default_max_chars"]))
    ask_parser.add_argument("--file")
    ask_parser.add_argument("--depth", type=int)
    ask_parser.add_argument("--max-files", type=int)
    ask_parser.add_argument("tool_command", choices=["explore", "callers", "impact", "node", "query"])
    ask_parser.add_argument("text", nargs="+")

    rem = sub.add_parser("remove", help="delete only W/.codegraph")
    rem.add_argument("--worktree", required=True)
    return parser


def _ensure_utf8_stdio() -> None:
    """Windows pipes default to cp1252; tool output may contain arrows or other unicode."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdio()
    args = _build_parser().parse_args(argv)
    action = args.action
    try:
        if action == "check":
            result = check_gate(args.worktree, args.files, args.cross_module == "yes")
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if action == "prepare":
            result = prepare(args.worktree)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if action == "remove":
            result = remove_index(args.worktree)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if action == "ask":
            text = " ".join(args.text)
            result = ask(
                args.worktree,
                args.tool_command,
                text,
                limit=args.limit,
                file=args.file,
                depth=args.depth,
                max_files=args.max_files,
            )
            sys.stdout.write(format_ask_output(result) + "\n")
            return 0 if result["ok"] else 1
    except CodeMapError as exc:
        if action == "ask":
            sys.stdout.write(f"[code_map] ask refused: {exc.reason}: {exc.message}\n{WARNING_LINE}\n")
            return 2
        print(
            json.dumps(
                {
                    "ok": False,
                    "action": action,
                    "error": "refused",
                    "reason": exc.reason,
                    "message": exc.message,
                },
                ensure_ascii=False,
            )
        )
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
