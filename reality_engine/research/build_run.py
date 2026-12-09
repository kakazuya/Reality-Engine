"""Audit trail for rebuilt stores (T-274, Shivam R9, 9 Dec 2026).

Every rebuilt store carries a ``build_run`` table: one row per batch. Every data row carries ``run_id``
(the batch that wrote it) and its source (``src_doc`` plus ``src_page``, or ``src_row`` for a row of another
table). A value without a run_id and a source is a defect.

Usage in a builder::

    run = BuildRun.start(method="build_truth_snapshot prices", script=__file__, reason="W1 F02 corp-action factors",
                         input_files=[...], model="none (script)", gateway="none", harness="python")
    run.write(con)                      # DuckDB or sqlite3 connection; creates the table if missing
    df["run_id"] = run.run_id
    ...
    run.finish(con)                     # sets finished_at

Columns: run_id (text, unique), method, script_path, git_commit, git_dirty (0/1), model, gateway, harness,
started_at, finished_at, reason, input_files (JSON list of {path, bytes, mtime}), bytes_written, notes.
"""
from __future__ import annotations

import json
import subprocess
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

DDL = """CREATE TABLE IF NOT EXISTS build_run (
    run_id TEXT PRIMARY KEY, method TEXT, script_path TEXT, git_commit TEXT, git_dirty INTEGER,
    model TEXT, gateway TEXT, harness TEXT, started_at TEXT, finished_at TEXT, reason TEXT,
    input_files TEXT, bytes_written BIGINT, notes TEXT)"""

SOURCE_COLUMNS = ("run_id", "src_doc", "src_page", "src_row")


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:  # noqa: BLE001 - audit metadata must never stop a build
        return ""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def describe_inputs(paths) -> list[dict]:
    out = []
    for p in paths or []:
        pp = Path(p)
        try:
            st = pp.stat()
            out.append({"path": str(p), "bytes": st.st_size, "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        except OSError:
            out.append({"path": str(p), "bytes": None, "mtime": None})
    return out


@dataclass
class BuildRun:
    run_id: str
    method: str
    script_path: str
    git_commit: str
    git_dirty: int
    model: str
    gateway: str
    harness: str
    started_at: str
    reason: str
    input_files: list = field(default_factory=list)
    finished_at: str | None = None
    bytes_written: int | None = None
    notes: str | None = None

    @classmethod
    def start(cls, method, script, reason, input_files=(), model="none (script)", gateway="none", harness="python",
              run_id: str | None = None) -> "BuildRun":
        return cls(
            run_id=run_id or f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}",
            method=method, script_path=str(script), git_commit=_git("rev-parse", "HEAD"),
            git_dirty=1 if _git("status", "--porcelain", "--untracked-files=no") else 0,
            model=model, gateway=gateway, harness=harness, started_at=_now(), reason=reason,
            input_files=describe_inputs(input_files),
        )

    def _row(self):
        return (self.run_id, self.method, self.script_path, self.git_commit, self.git_dirty, self.model, self.gateway,
                self.harness, self.started_at, self.finished_at, self.reason, json.dumps(self.input_files),
                self.bytes_written, self.notes)

    def write(self, con) -> None:
        """Insert or replace this run's row (works for DuckDB and sqlite3 connections)."""
        con.execute(DDL)
        con.execute("DELETE FROM build_run WHERE run_id = ?", [self.run_id])
        con.execute("INSERT INTO build_run VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", list(self._row()))

    def finish(self, con, bytes_written: int | None = None, notes: str | None = None) -> None:
        self.finished_at = _now()
        self.bytes_written = bytes_written
        self.notes = notes
        self.write(con)


def check_source_columns(columns) -> list[str]:
    """Return the audit-trail columns a table lacks (a table needs run_id and at least one of src_doc/src_row)."""
    cols = set(columns)
    missing = []
    if "run_id" not in cols:
        missing.append("run_id")
    if not ({"src_doc", "src_row"} & cols):
        missing.append("src_doc|src_row")
    return missing
