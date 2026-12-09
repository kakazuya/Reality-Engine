"""F34: operational manifests unchecked (doc_locations / raw_to_drive).

Audit: drive_index/doc_locations.db 2,822 drive_unlinked of 235,010 linked;
raw_to_drive.db 12 missing of 593,975; outside_doc/ratings_p20only stale copy.
Clean state: cleanup inventory records existence/status checks for
doc_locations.db and raw_to_drive.db (dry-run; refresh is a sync-pass op).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def test_F34_manifest_stores_checked_in_inventory():
    inv_path = _data_dir() / "cleanup_inventory.json"
    if not inv_path.is_file():
        dl = Path("D:/RealityEngine/drive_index/doc_locations.db")
        rd = [Path("D:/RealityEngine/drive_index/raw_to_drive.db")]
        raise AssertionError(
            f"F34: no cleanup_inventory.json; doc_locations.db exists={dl.is_file()}, "
            f"raw_to_drive found={[str(p) for p in rd]} (audit: 2,822 drive_unlinked, "
            f"12 missing). Run silo_hygiene dry-run.")
    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    items = inv.get("items", []) if isinstance(inv, dict) else inv
    blob = " ".join(str(i.get("path", "")) for i in items)
    assert "doc_locations" in blob, "F34: inventory does not check doc_locations.db"
    assert "raw_to_drive" in blob, "F34: inventory does not check raw_to_drive.db"
    assert "ratings_p20only" in blob, "F34: inventory does not flag stale ratings_p20only_2026-11-09.db"
