"""F31: stale parquet / pilot results_notes / pre-master copies flagged.

Audit: reality_engine/data/parquet stale Aug-Sep 2026 (146 MB);
pilot/results_notes.db stale duplicate (84.5 MB, stops 2026-10-16);
data/master_companies_pre_*.db sit inside live data dir.
Clean state: cleanup_inventory.json flags each with a clean/archive action.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def test_F31_stale_exports_flagged_in_inventory():
    inv_path = _data_dir() / "cleanup_inventory.json"
    if not inv_path.is_file():
        stale = [str(p) for p in (
            _data_dir() / "parquet",
            _data_dir() / "pilot/results_notes.db",
        ) if p.exists()]
        pre = sorted(str(p) for p in _data_dir().glob("master_companies_pre_*.db"))
        raise AssertionError(
            f"F31: no cleanup_inventory.json; stale exports present: {stale + pre} "
            f"(audit F31: parquet 146 MB stale, pilot/results_notes.db 84.5 MB duplicate). "
            f"Run silo_hygiene dry-run.")
    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    items = inv.get("items", []) if isinstance(inv, dict) else inv
    blob = " ".join(str(i.get("path", "")) for i in items)
    for needle in ("parquet", "results_notes"):
        assert needle in blob, f"F31: cleanup inventory does not flag {needle} (items={[i.get('path') for i in items][:10]})"
    assert "master_companies_pre" in blob, "F31: cleanup inventory does not flag master_companies_pre_*.db"
