"""F27: Telegram shard rebuild DEFERRED by Golden Rule (marker test).

F27 (682x obs_measure_new duplication across tg_build shards, 128M redundant
rows) is a full rebuild and is deferred until pilot step 5 passes
(DECISION_LOG 2026-12-09). This test only asserts the deferral is logged;
it passes on old and new data by design.
"""
from __future__ import annotations

import os
from pathlib import Path


def test_F27_telegram_rebuild_deferral_logged():
    p = Path(os.environ.get("W1_DECISION_LOG", "D:/RealityEngine/plans/DECISION_LOG.md"))
    assert p.is_file(), f"F27: decision log not found: {p}"
    txt = p.read_text(encoding="utf-8", errors="replace")
    assert "F27" in txt, "F27: deferral not mentioned in DECISION_LOG.md"
    assert ("Golden Rule" in txt or "GOLDEN RULE" in txt), (
        "F27: DECISION_LOG must cite the Golden Rule deferral for the Telegram shard rebuild")
