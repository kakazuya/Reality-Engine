"""Safely replace existing calls in calls.sqlite in ONE atomic transaction.

Unlike `apply_add235.py` (which only appends new `doc_hash`es), this tool replaces
already-stored documents identified by matching `doc_hash`, keeping existing
`doc_id`s, keeping `filings` and `companies.sqlite` (`call_company`) untouched,
keeping all three FTS5 indexes in step (no triggers exist on `calls.sqlite`),
retiring overlapping `furniture_cuts` / `applied_plans` rows so they never go
stale against rebuilt `turn_no`s, and writing an fsynced undo SQLite snapshot
so `--undo` restores the exact previous state (including original rowids).

Dry run is the default. Pass `--apply` to commit or `--undo <undo.sqlite>` to
revert. A target that lacks columns of the new build is refused; `--add-columns`
first adds them (nullable only) in the same transaction. Undo keeps the added
columns, empty.

Usage:
  python -I -B -X utf8 replace_calls.py --target calls.sqlite --source rebuilt.sqlite [--catalogue companies.sqlite]
  python -I -B -X utf8 replace_calls.py --target calls.sqlite --source rebuilt.sqlite --undo-db undo.sqlite --apply [--catalogue companies.sqlite]
  python -I -B -X utf8 replace_calls.py --target calls.sqlite --undo undo.sqlite
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

BASE_TABLES = ("documents", "call_date_candidates", "turns", "statements", "leftovers")
ID_COLS = {
    "documents": "doc_id",
    "call_date_candidates": "candidate_id",
    "turns": "turn_id",
    "statements": "stmt_id",
    "leftovers": "leftover_id",
}
FTS_TABLES = ("turns_fts", "statements_fts", "leftovers_fts")
LIVE_ONLY = ("furniture_cuts", "applied_plans")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fsync_file(path: Path) -> None:
    with open(path, "r+b") as f:
        os.fsync(f.fileno())


def _table_exists(conn: sqlite3.Connection, schema: str, name: str) -> bool:
    return bool(
        conn.execute(
            f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()
    )


def _table_cols(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA {schema}.table_info({table})")]


def _table_sig(conn: sqlite3.Connection, schema: str, table: str) -> list[tuple]:
    return [(r[1], (r[2] or "").upper(), r[3], r[5]) for r in conn.execute(f"PRAGMA {schema}.table_info({table})")]


def _missing_cols(target: sqlite3.Connection, source: sqlite3.Connection) -> dict[str, list[tuple]]:
    """{table: [(name, type, notnull, pk)]} held by the source and absent from the target."""
    out = {}
    for t in BASE_TABLES:
        have = set(_table_cols(target, "main", t))
        gone = [c for c in _table_sig(source, "main", t) if c[0] not in have]
        if gone:
            out[t] = gone
    return out


def _fts_integrity(conn: sqlite3.Connection) -> None:
    for t in FTS_TABLES:
        conn.execute(f"INSERT INTO {t}({t}) VALUES('integrity-check')")


def _delete_fts_for_docs(conn: sqlite3.Connection, doc_ids: list[int]) -> dict[str, int]:
    """Delete exact FTS5 entries for doc_ids BEFORE deleting base rows."""
    if not doc_ids:
        return {"turns_fts": 0, "statements_fts": 0, "leftovers_fts": 0}
    ph = ",".join("?" * len(doc_ids))
    # turns_fts (external content='turns', content_rowid='turn_id')
    t_rows = conn.execute(
        f"SELECT turn_id, text, speaker FROM main.turns WHERE doc_id IN ({ph}) ORDER BY turn_id",
        doc_ids,
    ).fetchall()
    for tid, text, spk in t_rows:
        conn.execute(
            "INSERT INTO main.turns_fts(turns_fts, rowid, text, speaker) VALUES('delete', ?, ?, ?)",
            (tid, text, spk),
        )
    # statements_fts (contentless content='')
    s_rows = conn.execute(
        f"SELECT s.stmt_id, substr(t.text, s.offset_start + 1, s.offset_end - s.offset_start) "
        f"FROM main.statements s JOIN main.turns t ON t.doc_id=s.doc_id AND t.turn_no=s.turn_no "
        f"WHERE s.doc_id IN ({ph}) AND s.offset_end > s.offset_start ORDER BY s.stmt_id",
        doc_ids,
    ).fetchall()
    for sid, sent in s_rows:
        conn.execute(
            "INSERT INTO main.statements_fts(statements_fts, rowid, sentence) VALUES('delete', ?, ?)",
            (sid, sent),
        )
    # leftovers_fts (external content='leftovers', content_rowid='leftover_id')
    l_rows = conn.execute(
        f"SELECT leftover_id, text FROM main.leftovers "
        f"WHERE doc_id IN ({ph}) AND text IS NOT NULL AND text != '' ORDER BY leftover_id",
        doc_ids,
    ).fetchall()
    for lid, text in l_rows:
        conn.execute(
            "INSERT INTO main.leftovers_fts(leftovers_fts, rowid, text) VALUES('delete', ?, ?)",
            (lid, text),
        )
    return {
        "turns_fts": len(t_rows),
        "statements_fts": len(s_rows),
        "leftovers_fts": len(l_rows),
    }


def _insert_fts_for_docs(conn: sqlite3.Connection, doc_ids: list[int]) -> dict[str, int]:
    """Insert exact FTS5 entries for doc_ids AFTER inserting base rows."""
    if not doc_ids:
        return {"turns_fts": 0, "statements_fts": 0, "leftovers_fts": 0}
    ph = ",".join("?" * len(doc_ids))
    t_cur = conn.execute(
        f"INSERT INTO main.turns_fts(rowid, text, speaker) "
        f"SELECT turn_id, text, speaker FROM main.turns WHERE doc_id IN ({ph}) ORDER BY turn_id",
        doc_ids,
    )
    s_cur = conn.execute(
        f"INSERT INTO main.statements_fts(rowid, sentence) "
        f"SELECT s.stmt_id, substr(t.text, s.offset_start + 1, s.offset_end - s.offset_start) "
        f"FROM main.statements s JOIN main.turns t ON t.doc_id=s.doc_id AND t.turn_no=s.turn_no "
        f"WHERE s.doc_id IN ({ph}) AND s.offset_end > s.offset_start ORDER BY s.stmt_id",
        doc_ids,
    )
    l_cur = conn.execute(
        f"INSERT INTO main.leftovers_fts(rowid, text) "
        f"SELECT leftover_id, text FROM main.leftovers "
        f"WHERE doc_id IN ({ph}) AND text IS NOT NULL AND text != '' ORDER BY leftover_id",
        doc_ids,
    )
    return {
        "turns_fts": t_cur.rowcount if t_cur.rowcount >= 0 else 0,
        "statements_fts": s_cur.rowcount if s_cur.rowcount >= 0 else 0,
        "leftovers_fts": l_cur.rowcount if l_cur.rowcount >= 0 else 0,
    }


def _sample_fts_probe(conn: sqlite3.Connection, doc_ids: list[int]) -> dict[str, bool]:
    ph = ",".join("?" * len(doc_ids))
    def _tok(s: str | None) -> str:
        m = re.search(r"[A-Za-z0-9]{4,}", s or "")
        return m.group(0) if m else ""

    checks = {
        "turns_fts": conn.execute(
            f"SELECT turn_id, text FROM main.turns WHERE doc_id IN ({ph}) AND length(text) >= 12 LIMIT 1",
            doc_ids,
        ).fetchone(),
        "leftovers_fts": conn.execute(
            f"SELECT leftover_id, text FROM main.leftovers WHERE doc_id IN ({ph}) AND length(text) >= 12 LIMIT 1",
            doc_ids,
        ).fetchone(),
        "statements_fts": conn.execute(
            f"SELECT s.stmt_id, substr(t.text, s.offset_start + 1, s.offset_end - s.offset_start) "
            f"FROM main.statements s JOIN main.turns t ON t.doc_id=s.doc_id AND t.turn_no=s.turn_no "
            f"WHERE s.doc_id IN ({ph}) AND s.offset_end - s.offset_start >= 12 LIMIT 1",
            doc_ids,
        ).fetchone(),
    }
    out = {}
    for fts, row in checks.items():
        if row is None:
            out[fts] = True  # nothing to probe
            continue
        tok = _tok(row[1])
        if not tok:
            out[fts] = True
            continue
        hit = conn.execute(
            f"SELECT rowid FROM main.{fts} WHERE {fts} MATCH ? AND rowid = ? LIMIT 1",
            (f'"{tok}"', row[0]),
        ).fetchone()
        out[fts] = bool(hit)
    return out


def _plan_info(target: Path, source: Path, catalogue: Path | None, add_columns: bool = False) -> dict:
    if not target.exists():
        raise SystemExit(f"refusing: target missing {target}")
    if not source.exists():
        raise SystemExit(f"refusing: source missing {source}")
    if catalogue is not None and not catalogue.exists():
        raise SystemExit(f"refusing: catalogue missing {catalogue}")

    with (
        closing(sqlite3.connect(f"file:{target}?mode=ro", uri=True)) as ct,
        closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as cs,
    ):
        for t in BASE_TABLES:
            if not _table_exists(ct, "main", t):
                raise SystemExit(f"refusing: target lacks table {t}")
            if not _table_exists(cs, "main", t):
                raise SystemExit(f"refusing: source lacks table {t}")
        missing_cols = _missing_cols(ct, cs)
        names = ", ".join(f"{t}.{c[0]}" for t, cols in missing_cols.items() for c in cols)
        if missing_cols and not add_columns:
            raise SystemExit(f"refusing: target lacks column(s) of the new build: {names}. "
                             "Rerun with --add-columns to add them first.")
        if any(c[2] or c[3] for cols in missing_cols.values() for c in cols):
            raise SystemExit(f"refusing: a missing column is NOT NULL or a key and cannot be added: {names}")
        for t in BASE_TABLES:
            added = missing_cols.get(t, [])
            if sorted(_table_sig(ct, "main", t) + added) != sorted(_table_sig(cs, "main", t)):
                raise SystemExit(f"refusing: schema differs on {t}")
        for fts in FTS_TABLES:
            if not _table_exists(ct, "main", fts):
                raise SystemExit(f"refusing: target lacks FTS table {fts}")

        src_docs = cs.execute("SELECT doc_id, doc_hash, symbol FROM documents ORDER BY doc_id").fetchall()
        if not src_docs:
            raise SystemExit("refusing: source has 0 documents")
        src_hashes = [r[1] for r in src_docs]
        if len(set(src_hashes)) != len(src_hashes):
            raise SystemExit("refusing: duplicate doc_hash in source")

        ph = ",".join("?" * len(src_hashes))
        tgt_docs = ct.execute(
            f"SELECT doc_id, doc_hash, symbol FROM documents WHERE doc_hash IN ({ph}) ORDER BY doc_id",
            src_hashes,
        ).fetchall()
        tgt_by_hash = {h: (did, sym) for did, h, sym in tgt_docs}
        missing = [h for h in src_hashes if h not in tgt_by_hash]
        if missing:
            raise SystemExit(f"refusing: {len(missing)} source doc_hash(es) not found in target (first: {missing[0]})")

        doc_ids = sorted(tgt_by_hash[h][0] for h in src_hashes)
        id_ph = ",".join("?" * len(doc_ids))
        for t in ("turns", "statements", "leftovers", "call_date_candidates"):
            orphan = cs.execute(
                f"SELECT COUNT(*) FROM {t} x LEFT JOIN documents d ON d.doc_id=x.doc_id WHERE d.doc_id IS NULL"
            ).fetchone()[0]
            if orphan:
                raise SystemExit(f"refusing: source {t} has {orphan} orphan doc_id rows")
        # Check statement offset derivation in source
        s_total = cs.execute("SELECT COUNT(*) FROM statements").fetchone()[0]
        s_der = cs.execute(
            "SELECT COUNT(*) FROM statements s JOIN turns t ON t.doc_id=s.doc_id AND t.turn_no=s.turn_no "
            "WHERE s.offset_end > s.offset_start"
        ).fetchone()[0]
        if s_der != s_total:
            raise SystemExit(f"refusing: source statements FTS derivation {s_der} != {s_total}")

        # Verify filings unchanged/present if table exists in both
        filings_checked = False
        if _table_exists(ct, "main", "filings") and _table_exists(cs, "main", "filings"):
            s_filings = sorted(cs.execute("SELECT doc_hash FROM filings").fetchall())
            t_filings = sorted(ct.execute(f"SELECT doc_hash FROM filings WHERE doc_hash IN ({ph})", src_hashes).fetchall())
            if [r[0] for r in s_filings] != sorted(src_hashes) or t_filings != s_filings:
                raise SystemExit("refusing: filings doc_hashes mismatch between target and source")
            filings_checked = True

        old_counts = {
            t: ct.execute(f"SELECT COUNT(*) FROM {t} WHERE doc_id IN ({id_ph})", doc_ids).fetchone()[0]
            for t in BASE_TABLES
        }
        new_counts = {t: cs.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in BASE_TABLES}
        live_only_overlap = {}
        for t in LIVE_ONLY:
            if _table_exists(ct, "main", t):
                live_only_overlap[t] = ct.execute(
                    f"SELECT COUNT(*) FROM {t} WHERE doc_id IN ({id_ph})", doc_ids
                ).fetchone()[0]
            else:
                live_only_overlap[t] = 0
        max_doc_id = ct.execute("SELECT COALESCE(MAX(doc_id),0) FROM documents").fetchone()[0]

    cat_matched = None
    if catalogue is not None:
        with closing(sqlite3.connect(f"file:{catalogue}?mode=ro", uri=True)) as cc:
            ph = ",".join("?" * len(src_hashes))
            cat_matched = cc.execute(
                f"SELECT COUNT(*) FROM call_company WHERE doc_hash IN ({ph})", src_hashes
            ).fetchone()[0]

    return {
        "mode": "dry_run",
        "target": str(target),
        "source": str(source),
        "catalogue": str(catalogue) if catalogue else None,
        "docs": len(doc_ids),
        "doc_ids": doc_ids,
        "doc_hashes": sorted(src_hashes),
        "target_max_doc_id": max_doc_id,
        "old_counts": old_counts,
        "new_counts": new_counts,
        "live_only_overlap": live_only_overlap,
        "filings_checked": filings_checked,
        "catalogue_rows_for_hashes": cat_matched,
        "add_columns": {t: [c[:2] for c in cols] for t, cols in missing_cols.items()},
    }


def _copy_cols(conn: sqlite3.Connection, table: str) -> list[str]:
    """Columns to copy; a table without an INTEGER PRIMARY KEY keeps its rowids too."""
    info = conn.execute(f"PRAGMA main.table_info({table})").fetchall()
    cols = [r[1] for r in info]
    has_pk = any(r[5] and r[2].upper() == "INTEGER" for r in info)
    return cols if has_pk else ["rowid", *cols]


def _fingerprints(conn: sqlite3.Connection, doc_ids: list[int]) -> dict[str, str]:
    """"table:rowid" -> hash of every row held for these documents."""
    id_ph = ",".join("?" * len(doc_ids))
    out = {}
    for t in (*BASE_TABLES, *LIVE_ONLY):
        if _table_exists(conn, "main", t):
            for row in conn.execute(f"SELECT rowid, * FROM main.{t} WHERE doc_id IN ({id_ph})", doc_ids):
                out[f"{t}:{row[0]}"] = hashlib.sha256(repr(tuple(row[1:])).encode("utf-8")).hexdigest()
    return out


def _snapshot_old_rows(conn: sqlite3.Connection, undo_db: Path, doc_ids: list[int], meta: dict) -> None:
    """Create and fsync an undo SQLite DB holding exact OLD rows for doc_ids."""
    if undo_db.exists():
        raise SystemExit(f"refusing: undo file already exists {undo_db}")
    undo_db.parent.mkdir(parents=True, exist_ok=True)
    tmp = undo_db.with_suffix(undo_db.suffix + ".tmp")
    if tmp.exists():
        tmp.unlink()
    id_ph = ",".join("?" * len(doc_ids))
    with closing(sqlite3.connect(str(tmp))) as cu:
        cu.execute("PRAGMA journal_mode=DELETE")
        cu.execute("CREATE TABLE undo_meta(k TEXT PRIMARY KEY, v TEXT)")
        for t in (*BASE_TABLES, *LIVE_ONLY):
            if not _table_exists(conn, "main", t):
                continue
            ddl = conn.execute(
                "SELECT sql FROM main.sqlite_master WHERE type='table' AND name=?", (t,)
            ).fetchone()[0]
            cu.execute(ddl)
            cols = _copy_cols(conn, t)
            qcols = ",".join(cols)
            qmarks = ",".join("?" * len(cols))
            rows = conn.execute(
                f"SELECT {qcols} FROM main.{t} WHERE doc_id IN ({id_ph})", doc_ids
            ).fetchall()
            if rows:
                cu.executemany(f"INSERT INTO {t}({qcols}) VALUES({qmarks})", rows)
        for k, v in meta.items():
            cu.execute("INSERT INTO undo_meta(k, v) VALUES(?, ?)", (k, json.dumps(v, ensure_ascii=False)))
        cu.commit()
    _fsync_file(tmp)
    os.replace(tmp, undo_db)
    _fsync_file(undo_db)


def apply_replace(target: Path, source: Path, undo_db: Path, catalogue: Path | None,
                  add_columns: bool = False) -> dict:
    info = _plan_info(target, source, catalogue, add_columns)
    if undo_db.exists():
        raise SystemExit(f"refusing: undo file already exists {undo_db}")
    doc_ids = info["doc_ids"]
    doc_hashes = info["doc_hashes"]
    id_ph = ",".join("?" * len(doc_ids))
    h_ph = ",".join("?" * len(doc_hashes))

    with closing(sqlite3.connect(f"file:{target}?mode=rw", uri=True)) as conn:
        conn.execute("PRAGMA busy_timeout=60000")
        attached = False
        try:
            conn.execute("ATTACH DATABASE ? AS src", (f"file:{source}?mode=ro",))
            attached = True
            conn.execute("BEGIN IMMEDIATE")

            for t, cols in info["add_columns"].items():
                for name, decl in cols:
                    conn.execute(f'ALTER TABLE main.{t} ADD COLUMN "{name}" {decl}')

            # Re-verify doc_hashes -> doc_ids inside write lock
            hash_to_old_id = dict(
                conn.execute(
                    f"SELECT doc_hash, doc_id FROM main.documents WHERE doc_hash IN ({h_ph})",
                    doc_hashes,
                ).fetchall()
            )
            if sorted(hash_to_old_id.values()) != doc_ids:
                raise SystemExit("refusing: target doc_ids changed before write lock")

            # Map source doc_id -> preserved target doc_id
            src_map = {
                sdid: hash_to_old_id[h]
                for sdid, h in conn.execute("SELECT doc_id, doc_hash FROM src.documents").fetchall()
            }
            if sorted(src_map.values()) != doc_ids:
                raise SystemExit("refusing: source doc_hash mapping changed")

            # Allocate new rowids strictly past MAX without changing MAX(doc_id)
            bases = {
                t: conn.execute(f"SELECT COALESCE(MAX({ID_COLS[t]}),0) FROM main.{t}").fetchone()[0]
                for t in BASE_TABLES if t != "documents"
            }

            # Read exact snapshot BEFORE deleting anything, and fsync undo DB before commit.
            meta = {
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "target": str(target),
                "source": str(source),
                "source_sha256": _sha256_file(source),
                "doc_ids": doc_ids,
                "doc_hashes": doc_hashes,
                "old_counts": info["old_counts"],
                "new_counts": info["new_counts"],
                "live_only_overlap": info["live_only_overlap"],
                "target_max_doc_id": info["target_max_doc_id"],
                "bases": bases,
            }
            _snapshot_old_rows(conn, undo_db, doc_ids, meta)

            # 1. Delete exact OLD FTS rows BEFORE deleting base rows.
            fts_deleted = _delete_fts_for_docs(conn, doc_ids)

            # 2. Delete old base rows + overlapping live-only rows.
            for t in ("statements", "leftovers", "turns", "call_date_candidates", "documents"):
                conn.execute(f"DELETE FROM main.{t} WHERE doc_id IN ({id_ph})", doc_ids)
            retired = {}
            for t in LIVE_ONLY:
                if _table_exists(conn, "main", t):
                    cur = conn.execute(f"DELETE FROM main.{t} WHERE doc_id IN ({id_ph})", doc_ids)
                    retired[t] = cur.rowcount if cur.rowcount >= 0 else 0
                else:
                    retired[t] = 0

            # 3. Insert NEW base rows preserving existing doc_id.
            doc_cols = _table_cols(conn, "main", "documents")
            q_doc_cols = ",".join(doc_cols)
            for sdid, tdid in sorted(src_map.items()):
                sel = ",".join("?" if c == "doc_id" else c for c in doc_cols)
                conn.execute(
                    f"INSERT INTO main.documents({q_doc_cols}) SELECT {sel} FROM src.documents WHERE doc_id=?",
                    (tdid, sdid),
                )

            for t in ("call_date_candidates", "turns", "statements", "leftovers"):
                id_col = ID_COLS[t]
                base = bases[t]
                cols = _table_cols(conn, "main", t)
                qcols = ",".join(cols)
                for sdid, tdid in sorted(src_map.items()):
                    params = []
                    sel_parts = []
                    for c in cols:
                        if c == id_col:
                            sel_parts.append(f"? + {c}")
                            params.append(base)
                        elif c == "doc_id":
                            sel_parts.append("?")
                            params.append(tdid)
                        else:
                            sel_parts.append(c)
                    params.append(sdid)
                    conn.execute(
                        f"INSERT INTO main.{t}({qcols}) SELECT {','.join(sel_parts)} FROM src.{t} WHERE doc_id=? ORDER BY {id_col}",
                        params,
                    )

            # 4. Insert NEW FTS rows.
            fts_inserted = _insert_fts_for_docs(conn, doc_ids)

            # 5. Verify MAX(doc_id) unchanged, integrity checks, and sample FTS probe BEFORE commit.
            new_max = conn.execute("SELECT COALESCE(MAX(doc_id),0) FROM main.documents").fetchone()[0]
            if new_max != info["target_max_doc_id"]:
                raise RuntimeError(f"MAX(doc_id) changed: {new_max} != {info['target_max_doc_id']}")
            qc = conn.execute("PRAGMA quick_check").fetchone()[0]
            if qc != "ok":
                raise RuntimeError(f"PRAGMA quick_check failed: {qc}")
            _fts_integrity(conn)
            probe = _sample_fts_probe(conn, doc_ids)
            if not all(probe.values()):
                raise RuntimeError(f"FTS sample probe failed: {probe}")

            # fingerprint the applied rows BEFORE commit: undo refuses without it
            with closing(sqlite3.connect(str(undo_db))) as cu:
                cu.execute("INSERT INTO undo_meta(k, v) VALUES('applied_rows', ?)",
                           (json.dumps(_fingerprints(conn, doc_ids)),))
                cu.commit()
            _fsync_file(undo_db)

            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            if attached:
                try:
                    conn.execute("DETACH DATABASE src")
                except Exception:
                    pass

    return {
        "mode": "apply",
        "target": str(target),
        "source": str(source),
        "undo_db": str(undo_db),
        "docs_replaced": len(doc_ids),
        "doc_ids": doc_ids,
        "target_max_doc_id": info["target_max_doc_id"],
        "old_counts": info["old_counts"],
        "new_counts": info["new_counts"],
        "retired_live_only": retired,
        "fts_deleted": fts_deleted,
        "fts_inserted": fts_inserted,
        "fts_sample_hits": probe,
        "quick_check": qc,
        "fts_integrity_check": "ok",
        "filings_checked": info["filings_checked"],
        "catalogue_rows_for_hashes": info["catalogue_rows_for_hashes"],
        "added_columns": info["add_columns"],
    }


def undo_replace(target: Path, undo_db: Path) -> dict:
    if not target.exists():
        raise SystemExit(f"refusing: target missing {target}")
    if not undo_db.exists():
        raise SystemExit(f"refusing: undo DB missing {undo_db}")

    with closing(sqlite3.connect(f"file:{undo_db}?mode=ro", uri=True)) as cu:
        meta = {k: json.loads(v) for k, v in cu.execute("SELECT k, v FROM undo_meta").fetchall()}
    doc_ids = meta["doc_ids"]
    doc_hashes = meta["doc_hashes"]
    id_ph = ",".join("?" * len(doc_ids))
    h_ph = ",".join("?" * len(doc_hashes))

    with closing(sqlite3.connect(f"file:{target}?mode=rw", uri=True)) as conn:
        conn.execute("PRAGMA busy_timeout=60000")
        attached = False
        try:
            conn.execute("ATTACH DATABASE ? AS und", (f"file:{undo_db}?mode=ro",))
            attached = True
            conn.execute("BEGIN IMMEDIATE")

            cur_hashes = sorted(
                r[0] for r in conn.execute(f"SELECT doc_hash FROM main.documents WHERE doc_id IN ({id_ph})", doc_ids)
            )
            if cur_hashes != sorted(doc_hashes):
                raise SystemExit("refusing: target doc_hashes for doc_ids do not match undo DB")

            # Verify current counts match what apply wrote so we don't clobber later edits.
            cur_counts = {
                t: conn.execute(f"SELECT COUNT(*) FROM main.{t} WHERE doc_id IN ({id_ph})", doc_ids).fetchone()[0]
                for t in BASE_TABLES
            }
            if cur_counts != meta["new_counts"]:
                raise SystemExit(f"refusing: target counts changed since apply: {cur_counts} != {meta['new_counts']}")

            applied = meta.get("applied_rows")
            if applied is None:
                raise SystemExit("refusing: undo DB has no fingerprint of the applied rows")
            now = _fingerprints(conn, doc_ids)
            edited = sorted(k for k in set(applied) | set(now) if applied.get(k) != now.get(k))
            if edited:
                raise SystemExit(f"refusing: {len(edited)} row(s) edited since apply: {', '.join(edited[:20])}")

            # 1. Delete NEW FTS rows BEFORE deleting new base rows.
            fts_deleted = _delete_fts_for_docs(conn, doc_ids)

            # 2. Delete NEW base rows + any live-only rows on those doc_ids.
            for t in ("statements", "leftovers", "turns", "call_date_candidates", "documents"):
                conn.execute(f"DELETE FROM main.{t} WHERE doc_id IN ({id_ph})", doc_ids)
            for t in LIVE_ONLY:
                if _table_exists(conn, "main", t):
                    conn.execute(f"DELETE FROM main.{t} WHERE doc_id IN ({id_ph})", doc_ids)

            # 3. Restore exact OLD base rows (original rowids) + retired live-only rows.
            for t in BASE_TABLES:
                cols = ",".join(_table_cols(conn, "main", t))
                conn.execute(f"INSERT INTO main.{t}({cols}) SELECT {cols} FROM und.{t}")
            restored_live_only = {}
            for t in LIVE_ONLY:
                if _table_exists(conn, "main", t) and _table_exists(conn, "und", t):
                    cols = ",".join(_copy_cols(conn, t))
                    cur = conn.execute(f"INSERT INTO main.{t}({cols}) SELECT {cols} FROM und.{t}")
                    restored_live_only[t] = cur.rowcount if cur.rowcount >= 0 else 0

            # 4. Restore exact OLD FTS rows.
            fts_inserted = _insert_fts_for_docs(conn, doc_ids)

            # 5. Verify restored counts + integrity checks BEFORE commit.
            after_counts = {
                t: conn.execute(f"SELECT COUNT(*) FROM main.{t} WHERE doc_id IN ({id_ph})", doc_ids).fetchone()[0]
                for t in BASE_TABLES
            }
            if after_counts != meta["old_counts"]:
                raise RuntimeError(f"restored counts mismatch: {after_counts} != {meta['old_counts']}")
            qc = conn.execute("PRAGMA quick_check").fetchone()[0]
            if qc != "ok":
                raise RuntimeError(f"PRAGMA quick_check failed after undo: {qc}")
            _fts_integrity(conn)
            probe = _sample_fts_probe(conn, doc_ids)
            if not all(probe.values()):
                raise RuntimeError(f"FTS sample probe failed after undo: {probe}")

            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            if attached:
                try:
                    conn.execute("DETACH DATABASE und")
                except Exception:
                    pass

    return {
        "mode": "undo",
        "target": str(target),
        "undo_db": str(undo_db),
        "docs_restored": len(doc_ids),
        "restored_counts": after_counts,
        "restored_live_only": restored_live_only,
        "fts_deleted": fts_deleted,
        "fts_inserted": fts_inserted,
        "fts_sample_hits": probe,
        "quick_check": qc,
        "fts_integrity_check": "ok",
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Replace existing calls in calls.sqlite atomically (dry run by default).")
    ap.add_argument("--target", required=True, type=Path, help="Path to target calls.sqlite")
    ap.add_argument("--source", type=Path, help="Path to rebuilt calls SQLite (for dry run / --apply)")
    ap.add_argument("--catalogue", type=Path, help="Optional companies.sqlite to verify call_company rows exist")
    ap.add_argument("--undo-db", type=Path, help="Path to new undo SQLite snapshot (required with --apply)")
    ap.add_argument("--apply", action="store_true", help="Commit changes (default is dry run)")
    ap.add_argument("--undo", type=Path, help="Restore target from an existing undo SQLite snapshot")
    ap.add_argument("--add-columns", action="store_true",
                    help="Add the nullable columns of the new build that the target lacks")
    args = ap.parse_args(argv)

    if args.undo is not None:
        if args.apply:
            raise SystemExit("refusing: pass either --apply or --undo, not both")
        res = undo_replace(args.target, args.undo)
    elif args.apply:
        if args.source is None or args.undo_db is None:
            raise SystemExit("refusing: --apply requires --source and --undo-db")
        res = apply_replace(args.target, args.source, args.undo_db, args.catalogue, args.add_columns)
    else:
        if args.source is None:
            raise SystemExit("refusing: dry run requires --source")
        res = _plan_info(args.target, args.source, args.catalogue, args.add_columns)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
