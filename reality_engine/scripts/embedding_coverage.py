"""Which documents are embedded by which model (Owner, 2026-10-20: keep each embedding model's work separate, so it is
clear which transcripts Nemotron has done, which are still to do, and which only have the old bge vectors).

Reads the vector indexes under data/ (each = chunk_ids.npy [+ done.npy]; an index without done.npy counts every listed
chunk as embedded) and document_chunks / raw_documents (read-only). Writes data/embedding_coverage.db (its own file: no
writer contention with the main DB), rebuilt on every run:
  doc_coverage(doc_id, source_type, symbol, published_date, n_chunks, <model>_done ...)   one row per document
  summary(source_type, model, docs, docs_full, docs_partial, chunks, chunks_done)
Note: DeepSeek concall reading (data/concall_facts.db) stores extracted facts, not embeddings; it is not an index here.

    python -m reality_engine.scripts.embedding_coverage
"""
import sqlite3
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "reality_engine" / "data"
DB = DATA / "equity_intelligence.db"
OUT = DATA / "embedding_coverage.db"
INDEXES = {   # column name: (folder, model)
    "bge_small": ("vector_index", "bge-small-en-v1.5 (live search)"),
    "gemma_gpu": ("vector_index_gemma", "EmbeddingGemma-300m, local GPU"),
    "qwen8b": ("vector_index_qwen8b", "Qwen3-Embedding-8B, Nebius (tiers 0-2)"),
    "qwen8b_ar": ("vector_index_qwen8b_ar", "Qwen3-Embedding-8B, Nebius (annual reports)"),
    "nemotron8b": ("vector_index_nemotron8b", "Nemotron-3-Embed-8B, DeepInfra (tiers 0-2)"),
}


def main():
    t0 = time.time()
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=120)
    sym_of = {}
    cid, did = [], []
    for c, d, s in con.execute("SELECT chunk_id, doc_id, symbol FROM document_chunks"):   # symbol lives on the chunks
        cid.append(c); did.append(d)
        if s and d not in sym_of:
            sym_of[d] = s
    cid, did = np.asarray(cid), np.asarray(did)
    docs = {d: (st, sym_of.get(d), pub) for d, st, pub in con.execute(
        "SELECT doc_id, source_type, published_date FROM raw_documents")}
    order = np.argsort(cid); cid, did = cid[order], did[order]
    uniq, inv = np.unique(did, return_inverse=True)
    n_chunks = np.bincount(inv)
    cols = {}
    for col, (folder, _) in INDEXES.items():
        ip = DATA / folder / "chunk_ids.npy"
        if not ip.exists():
            continue
        ids = np.load(ip)
        dp = DATA / folder / "done.npy"
        ids = ids[np.load(dp)] if dp.exists() else ids
        hit = np.isin(cid, ids)
        cols[col] = np.bincount(inv, weights=hit, minlength=len(uniq)).astype(int)
    out = sqlite3.connect(OUT)
    out.executescript("DROP TABLE IF EXISTS doc_coverage; DROP TABLE IF EXISTS summary; DROP TABLE IF EXISTS models;")
    out.execute(f"CREATE TABLE doc_coverage (doc_id INTEGER PRIMARY KEY, source_type TEXT, symbol TEXT, published_date TEXT,"
                f" n_chunks INTEGER, {', '.join(c + '_done INTEGER' for c in cols)})")
    rows = [(int(d), *docs.get(int(d), (None, None, None)), int(n_chunks[i]), *(int(cols[c][i]) for c in cols))
            for i, d in enumerate(uniq)]
    out.executemany(f"INSERT INTO doc_coverage VALUES ({','.join('?' * (5 + len(cols)))})", rows)
    out.execute("CREATE TABLE models (col TEXT, folder TEXT, model TEXT)")
    out.executemany("INSERT INTO models VALUES (?,?,?)", [(c, *INDEXES[c]) for c in cols])
    out.execute("CREATE TABLE summary (source_type TEXT, model TEXT, docs INTEGER, docs_full INTEGER, docs_partial INTEGER,"
                " chunks INTEGER, chunks_done INTEGER)")
    for c in cols:
        out.execute(f"""INSERT INTO summary SELECT source_type, '{c}', COUNT(*), SUM({c}_done = n_chunks),
                        SUM({c}_done > 0 AND {c}_done < n_chunks), SUM(n_chunks), SUM({c}_done)
                        FROM doc_coverage GROUP BY source_type""")
    out.execute("CREATE INDEX idx_cov_type ON doc_coverage(source_type, symbol)")
    out.commit()
    print(f"{len(rows):,} documents, {len(cid):,} chunks, indexes {list(cols)} ({time.time() - t0:.0f} s)")
    for st in ("CONCALL_TRANSCRIPT", "PIB_Press_Release", "INVESTOR_PRESENTATION", "ANNUAL_REPORT"):
        print(st)
        for m, d, full, part, ch, dn in out.execute(
                "SELECT model, docs, docs_full, docs_partial, chunks, chunks_done FROM summary WHERE source_type=?", (st,)):
            print(f"  {m:11} docs full {full:6,}/{d:,}  partial {part:5,}   chunks {dn:9,}/{ch:,}")


if __name__ == "__main__":
    main()
