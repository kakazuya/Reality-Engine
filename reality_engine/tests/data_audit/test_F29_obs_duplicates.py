"""F29 (duplicate part): byte-identical deck_n2.db duplicate flagged/removed.

Audit: D:/RealityEngine/t238/deck_n.db and deck_n2.db are count-identical
468.6 MB copies (761,275 observations, 58 http_429 each). Clean state:
cleanup_inventory.json in W1_DATA records the confirmed duplicate with a
delete action (dry-run by default; --apply-cleanup executes).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _data_dir() -> Path:
    return Path(os.environ.get("W1_DATA", REPO / "reality_engine/data"))


def _inventory():
    p = _data_dir() / "cleanup_inventory.json"
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def test_F29_duplicate_deck_store_in_cleanup_inventory():
    inv = _inventory()
    dup = Path("D:/RealityEngine/t238/deck_n2.db")
    if inv is None:
        sizes = []
        for name in ("deck_n.db", "deck_n2.db"):
            q = Path(f"D:/RealityEngine/t238/{name}")
            sizes.append(q.stat().st_size if q.is_file() else None)
        raise AssertionError(
            f"F29: no cleanup_inventory.json under W1_DATA; confirmed duplicate "
            f"deck_n2.db present={dup.is_file()} sizes(deck_n,deck_n2)={sizes} "
            f"(audit: identical 468,570,112-byte copies). Run silo_hygiene dry-run.")
    items = inv.get("items", []) if isinstance(inv, dict) else inv
    hit = [i for i in items if "deck_n2" in str(i.get("path", ""))]
    assert hit, "F29: cleanup inventory does not mention deck_n2.db duplicate"
    assert any(i.get("action") in ("delete_duplicate", "delete", "archive") for i in hit), (
        f"F29: deck_n2 item lacks delete/archive action: {hit}")
