"""F28 (fixture part only): test-fixture docs 53/56 quarantined, not served.

Audit: doc_id=53 PHASE5_DISTILL2 (52 AV chunks, NULL timestamps) and
doc_id=56 PHASE5_DEMO_MILESTONE live in equity_intelligence.db
document_chunks/raw_documents. Full F28 rebuild is Golden-Rule deferred;
clean state here = substrate_hygiene quarantine rules cover both docs in
both tables (repo check; old code has no such rules).
"""
from __future__ import annotations


def test_F28_fixture_docs_quarantined_by_rule():
    from reality_engine.processing.substrate_hygiene import QUARANTINE_RULES

    hits = {(r.get("table_name"), r.get("where", "")) for r in QUARANTINE_RULES}
    for table in ("document_chunks", "raw_documents"):
        ok = any(t == table and "doc_id" in w and "53" in w and "56" in w for t, w in hits)
        assert ok, (
            f"F28: no substrate_hygiene quarantine rule for fixture doc_id IN (53,56) "
            f"on {table} (audit F28 fixture leakage). Add rules; do not rewrite the 57 GB store.")
