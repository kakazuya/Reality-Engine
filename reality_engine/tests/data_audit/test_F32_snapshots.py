"""F32: >2 DuckDB snapshots locally (SSD protocol rule 13).

Audit: snapshots/ holds truth_2026-11-04 (9.22 GB) + truth_2026-11-09
(2.10 GB) beyond the latest two (11.32 GB). Clean state: cleanup inventory
archives exactly those two to gdrive: and never the protected
truth_2026-12-05 / truth_2026-12-08.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PROTECTED = ("truth_2026-12-05.duckdb", "truth_2026-12-08.duckdb")


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def test_F32_old_snapshots_in_archive_plan():
    inv_path = _data_dir() / "cleanup_inventory.json"
    if not inv_path.is_file():
        snaps = sorted(p.name for p in (_data_dir() / "snapshots").glob("truth_*.duckdb"))
        raise AssertionError(
            f"F32: no cleanup_inventory.json; local snapshots={snaps} (audit: 4 files, "
            f"11.32 GB beyond latest two). Run silo_hygiene dry-run.")
    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    items = inv.get("items", []) if isinstance(inv, dict) else inv
    archive = {Path(str(i.get("path", ""))).name: i.get("action", "") for i in items}
    for name in ("truth_2026-11-04.duckdb", "truth_2026-11-09.duckdb"):
        assert name in archive, f"F32: {name} missing from cleanup inventory"
        assert "archive" in str(archive[name]), f"F32: {name} action={archive[name]!r} (want archive to gdrive:)"
    for name in PROTECTED:
        act = str(archive.get(name, ""))
        assert "delete" not in act and "archive" not in act, f"F32: protected {name} must never be archived/deleted (action={act!r})"
