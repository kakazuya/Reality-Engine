"""F33: chunks_v2.db deleted 2026-11-07 but still referenced as live.

Audit: 23 repo files still cite chunks_v2.db / vector_index_qwen8b*.
Clean state (repo): AGENTS.md notes both were deleted/archived 2026-11-07,
and load_deck_chunks.py / eval_retrieval.py fail with an archived-store
message instead of targeting the dead default.
"""
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def test_F33_chunks_v2_archived_guards():
    agents = (REPO / "AGENTS.md").read_text(encoding="utf-8", errors="replace")
    assert "chunks_v2" in agents and "2026-11-07" in agents, (
        "F33: AGENTS.md does not note chunks_v2.db deleted/archived 2026-11-07")
    assert "vector_index_qwen8b" in agents, "F33: AGENTS.md does not note vector_index_qwen8b* archived"
    loader = (REPO / "reality_engine/scripts/load_deck_chunks.py").read_text(encoding="utf-8", errors="replace")
    assert "archived" in loader.lower() and "2026-11-07" in loader, (
        "F33: load_deck_chunks.py lacks archived-store guard for chunks_v2.db")
    ev = (REPO / "reality_engine/scripts/eval_retrieval.py").read_text(encoding="utf-8", errors="replace")
    assert "archived" in ev.lower() and "2026-11-07" in ev, (
        "F33: eval_retrieval.py lacks archived-store guard for absent chunks_v2.db")
