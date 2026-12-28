"""Apply (or undo) an added calls store into calls.sqlite AND companies.sqlite.

Two SQLite files cannot share one atomic commit in WAL mode, so order is strict:
  1. Write the matching `call_company` rows to companies.sqlite first (unknown hashes harm nothing).
  2. Write calls + FTS + filings to calls.sqlite in ONE BEGIN IMMEDIATE transaction.
No full copy of the 2 GB calls.sqlite is made. Instead, live SHA-256, file size, counts,
and live-only tables are checked against the plan, and the undo manifest (by doc_hash) is
written and fsynced BEFORE committing calls.sqlite.

Usage:
  python -I -B -X utf8 apply_add235.py --plan   --target ... --catalogue ... --source ... --identity ... --plan-file plan.json
  python -I -B -X utf8 apply_add235.py --check  --target ... --catalogue ... --source ... --plan-file plan.json
  python -I -B -X utf8 apply_add235.py --apply  --target ... --catalogue ... --source ... --plan-file plan.json --out-dir ...
  python -I -B -X utf8 apply_add235.py --undo undo_add235.json --target ... --catalogue ... --out-dir ...
  python -I -B -X utf8 apply_add235.py --restore backup.sqlite --target ...
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path

TABLES = ["documents", "call_date_candidates", "turns", "statements", "leftovers", "filings"]
LIVE_ONLY = ["furniture_cuts", "applied_plans"]
ID_COLS = [
    ("documents", "doc_id"),
    ("call_date_candidates", "candidate_id"),
    ("turns", "turn_id"),
    ("statements", "stmt_id"),
    ("leftovers", "leftover_id"),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json_fsync(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def db_counts(path: Path) -> dict:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        out = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}
        out["statuses"] = dict(conn.execute("SELECT status,COUNT(*) FROM documents GROUP BY 1"))
        out["date_states"] = dict(conn.execute("SELECT call_date_state,COUNT(*) FROM documents GROUP BY 1"))
        out["filing_sure"] = {str(r[0]): r[1] for r in conn.execute("SELECT sure,COUNT(*) FROM filings GROUP BY 1")}
        out["filing_how"] = {str(r[0]): r[1] for r in conn.execute("SELECT how,COUNT(*) FROM filings GROUP BY 1")}
        return out


def live_only_counts(path: Path) -> dict:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        tabs = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {
            t: (conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] if t in tabs else None)
            for t in LIVE_ONLY
        }


def catalogue_count(path: Path) -> int:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT COUNT(*) FROM call_company").fetchone()[0]


def table_cols(conn: sqlite3.Connection, schema: str, table: str) -> list[tuple]:
    return [(r[1], (r[2] or "").upper(), r[3], r[5]) for r in conn.execute(f"PRAGMA {schema}.table_info({table})")]


def fts_integrity(conn: sqlite3.Connection) -> None:
    for t in ("turns_fts", "statements_fts", "leftovers_fts"):
        conn.execute(f"INSERT INTO {t}({t}) VALUES('integrity-check')")


def _merge_counts(a: dict, b: dict) -> dict:
    out = {}
    for k in TABLES:
        out[k] = a[k] + b[k]
    for k in ("statuses", "date_states", "filing_sure", "filing_how"):
        c = Counter(a[k])
        c.update(b[k])
        out[k] = dict(sorted(c.items(), key=lambda kv: str(kv[0])))
    return out


def compute_catalogue_rows(source: Path, identity: Path) -> list[list]:
    """Match source calls to companies using the exact rules of call_company.py.

    Accepts either a DuckDB identity store (e.g. identity_v2.duckdb) or the existing
    companies.sqlite sidecar (reading its `alias` table, no DuckDB dependency).
    """
    try:
        from reality_engine.scripts import call_company as cc
    except ImportError:
        here = Path(__file__).resolve().parent
        for cand in (here, here / "code", here.parents[2] if len(here.parents) > 2 else here):
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
        try:
            from reality_engine.scripts import call_company as cc
        except ImportError:
            import call_company as cc  # plain script beside call_company.py

    isins: dict[str, set[str]] = defaultdict(set)
    symbols: dict[str, list[tuple]] = defaultdict(list)
    names: dict[str, str | None] = {}
    if identity.suffix.lower() in (".sqlite", ".db"):
        with closing(sqlite3.connect(f"file:{identity}?mode=ro", uri=True)) as cat:
            for sid, kind, value, lo, hi, nm in cat.execute(
                "SELECT company_id, kind, value, valid_from, valid_to, name_today "
                "FROM alias WHERE value IS NOT NULL AND company_id IS NOT NULL"
            ):
                names[sid] = nm
                key = value.strip().upper()
                if kind == "isin":
                    isins[key].add(sid)
                elif kind in ("nse_symbol", "bse_code"):
                    symbols[key].append((sid, lo, hi))
    else:
        import duckdb
        with closing(duckdb.connect(str(identity), read_only=True)) as src:
            securities = src.execute(
                "SELECT security_id,name_current,isin_current,nse_symbol_current FROM security"
            ).fetchall()
            aliases = set(
                src.execute(
                    "SELECT security_id,attr,value,CAST(valid_from AS VARCHAR),CAST(valid_to AS VARCHAR) "
                    "FROM security_name WHERE value IS NOT NULL AND security_id IS NOT NULL"
                ).fetchall()
            )
        for sid, name, isin, sym in securities:
            names[sid] = name
            for kind, value in (("name", name), ("isin", isin), ("nse_symbol", sym)):
                if value:
                    aliases.add((sid, kind, value, None, None))
        for sid, kind, value, lo, hi in aliases:
            key = value.strip().upper()
            if kind == "isin":
                isins[key].add(sid)
            elif kind in ("nse_symbol", "bse_code"):
                symbols[key].append((sid, lo, hi))

    rows = []
    for row in cc.documents(str(source)):
        sid, method = cc._decide(row, isins, symbols)
        if sid and not names.get(sid):
            sid, method = None, "missing current name"
        rows.append([row[0], sid, names.get(sid), method, int(bool(sid))])
    rows.sort(key=lambda r: r[0])
    return rows


def make_plan(target: Path, catalogue: Path, source: Path, identity: Path, plan_file: Path) -> dict:
    for p, label in ((target, "target"), (catalogue, "catalogue"), (source, "source"), (identity, "identity")):
        if not p.exists():
            raise SystemExit(f"refusing: {label} missing {p}")
    t_before = db_counts(target)
    s_counts = db_counts(source)
    lo_before = live_only_counts(target)
    cat_before = catalogue_count(catalogue)
    cat_rows = compute_catalogue_rows(source, identity)
    with closing(sqlite3.connect(f"file:{target}?mode=ro", uri=True)) as ct:
        tmax = ct.execute("SELECT COALESCE(MAX(doc_id),0) FROM documents").fetchone()[0]
    with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as cs:
        sids = [r[0] for r in cs.execute("SELECT doc_id FROM documents ORDER BY doc_id")]
        shs = sorted(r[0] for r in cs.execute("SELECT doc_hash FROM documents"))
    if sids != list(range(1, len(sids) + 1)):
        raise SystemExit("refusing: source doc_ids not 1..N")
    if [r[0] for r in cat_rows] != shs:
        raise SystemExit("refusing: catalogue rows do not match source doc_hashes")
    cat_summary = dict(Counter(f"{r[4]}:{r[3]}" for r in cat_rows))
    spec = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "target": str(target),
        "target_sha256_before": sha256_file(target),
        "target_size_before": target.stat().st_size,
        "target_max_doc_id": tmax,
        "target_before": t_before,
        "target_live_only_before": lo_before,
        "catalogue": str(catalogue),
        "catalogue_sha256_before": sha256_file(catalogue),
        "catalogue_size_before": catalogue.stat().st_size,
        "catalogue_count_before": cat_before,
        "source": str(source),
        "source_sha256": sha256_file(source),
        "source_counts": s_counts,
        "expected_after": _merge_counts(t_before, s_counts),
        "expected_live_only_after": lo_before,
        "expected_catalogue_after": cat_before + len(cat_rows),
        "expected_new_doc_id_first": tmax + sids[0],
        "expected_new_doc_id_last": tmax + sids[-1],
        "expected_new_doc_ids_count": len(sids),
        "doc_hashes": shs,
        "catalogue_summary": cat_summary,
        "catalogue_rows": cat_rows,
    }
    write_json_fsync(plan_file, spec)
    return spec


def check_preconditions(target: Path, catalogue: Path, source: Path, plan_file: Path) -> dict:
    for p, label in ((target, "target"), (catalogue, "catalogue"), (source, "source"), (plan_file, "plan")):
        if not p.exists():
            raise SystemExit(f"refusing: {label} missing {p}")
    spec = json.loads(plan_file.read_text(encoding="utf-8"))
    th = sha256_file(target)
    if th != spec["target_sha256_before"]:
        raise SystemExit(f"refusing: target sha256 changed: {th} != {spec['target_sha256_before']}")
    if target.stat().st_size != spec["target_size_before"]:
        raise SystemExit("refusing: target size changed since plan")
    ch = sha256_file(catalogue)
    if ch != spec["catalogue_sha256_before"]:
        raise SystemExit(f"refusing: catalogue sha256 changed: {ch} != {spec['catalogue_sha256_before']}")
    if catalogue.stat().st_size != spec["catalogue_size_before"]:
        raise SystemExit("refusing: catalogue size changed since plan")
    sh = sha256_file(source)
    if sh != spec["source_sha256"]:
        raise SystemExit(f"refusing: source sha256 differs: {sh} != {spec['source_sha256']}")

    if db_counts(target) != spec["target_before"]:
        raise SystemExit("refusing: target counts differ from plan")
    if db_counts(source) != spec["source_counts"]:
        raise SystemExit("refusing: source counts differ from plan")
    if live_only_counts(target) != spec["target_live_only_before"]:
        raise SystemExit("refusing: target live-only tables differ from plan")
    if catalogue_count(catalogue) != spec["catalogue_count_before"]:
        raise SystemExit("refusing: catalogue count differs from plan")

    with (
        closing(sqlite3.connect(f"file:{target}?mode=ro", uri=True)) as ct,
        closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as cs,
        closing(sqlite3.connect(f"file:{catalogue}?mode=ro", uri=True)) as cc,
    ):
        for t in TABLES:
            if table_cols(ct, "main", t) != table_cols(cs, "main", t):
                raise SystemExit(f"refusing: schema differs on {t}")
        ttabs = {r[0] for r in ct.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "documents" not in ttabs:
            raise SystemExit("refusing: target lacks documents table")
        shs = sorted(r[0] for r in cs.execute("SELECT doc_hash FROM documents"))
        if shs != spec["doc_hashes"]:
            raise SystemExit("refusing: source doc_hashes differ from plan")
        if [r[0] for r in spec["catalogue_rows"]] != shs:
            raise SystemExit("refusing: catalogue_rows do not match doc_hashes")
        ph = ",".join("?" * len(shs))
        if ct.execute(f"SELECT COUNT(*) FROM documents WHERE doc_hash IN ({ph})", shs).fetchone()[0]:
            raise SystemExit("refusing: doc_hash already in target.documents")
        if ct.execute(f"SELECT COUNT(*) FROM filings WHERE doc_hash IN ({ph})", shs).fetchone()[0]:
            raise SystemExit("refusing: doc_hash already in target.filings")
        if cc.execute(f"SELECT COUNT(*) FROM call_company WHERE doc_hash IN ({ph})", shs).fetchone()[0]:
            raise SystemExit("refusing: doc_hash already in catalogue.call_company")
        fhs = sorted(r[0] for r in cs.execute("SELECT doc_hash FROM filings"))
        if fhs != shs:
            raise SystemExit("refusing: source filings doc_hashes != source documents doc_hashes")
        for t in ("turns", "statements", "leftovers", "call_date_candidates"):
            orphan = cs.execute(
                f"SELECT COUNT(*) FROM {t} x LEFT JOIN documents d ON d.doc_id=x.doc_id WHERE d.doc_id IS NULL"
            ).fetchone()[0]
            if orphan:
                raise SystemExit(f"refusing: source {t} has {orphan} orphan doc_id rows")
        der = cs.execute(
            "SELECT COUNT(*) FROM statements s JOIN turns t ON t.doc_id=s.doc_id AND t.turn_no=s.turn_no "
            "WHERE s.offset_end > s.offset_start"
        ).fetchone()[0]
        nst = cs.execute("SELECT COUNT(*) FROM statements").fetchone()[0]
        if der != nst:
            raise SystemExit(f"refusing: source statements FTS derivation {der} != statements {nst}")
        tmax = ct.execute("SELECT COALESCE(MAX(doc_id),0) FROM documents").fetchone()[0]
        if tmax != spec["target_max_doc_id"]:
            raise SystemExit(f"refusing: target max doc_id {tmax} != plan {spec['target_max_doc_id']}")
        sids = [r[0] for r in cs.execute("SELECT doc_id FROM documents ORDER BY doc_id")]
        if sids != list(range(1, len(sids) + 1)):
            raise SystemExit("refusing: source doc_ids not 1..N")
        if (tmax + sids[0], tmax + sids[-1], len(sids)) != (
            spec["expected_new_doc_id_first"],
            spec["expected_new_doc_id_last"],
            spec["expected_new_doc_ids_count"],
        ):
            raise SystemExit("refusing: expected new doc_id span differs from plan")
    return spec


def apply_merge(target: Path, catalogue: Path, source: Path, plan_file: Path, out_dir: Path, spec: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    undo_file = out_dir / "undo_add235.json"
    result_file = out_dir / "apply_result.json"
    doc_hashes = spec["doc_hashes"]
    cat_rows = spec["catalogue_rows"]
    plan_sha = sha256_file(plan_file)
    ph = ",".join("?" * len(doc_hashes))

    # Step 1: Catalogue FIRST (unknown hashes harm nothing).
    undo_pre = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "phase": "before_catalogue_commit",
        "target": str(target),
        "catalogue": str(catalogue),
        "source": str(source),
        "plan_file": str(plan_file),
        "plan_sha256": plan_sha,
        "doc_hashes": doc_hashes,
        "expected_before": spec["target_before"],
        "expected_live_only_before": spec["target_live_only_before"],
        "expected_catalogue_before": spec["catalogue_count_before"],
    }
    write_json_fsync(undo_file, undo_pre)

    with closing(sqlite3.connect(f"file:{catalogue}?mode=rw", uri=True)) as cc:
        cc.execute("PRAGMA busy_timeout=60000")
        try:
            cc.execute("BEGIN IMMEDIATE")
            if cc.execute(f"SELECT COUNT(*) FROM call_company WHERE doc_hash IN ({ph})", doc_hashes).fetchone()[0]:
                raise SystemExit("refusing: doc_hash appeared in catalogue.call_company before insert")
            if cc.execute("SELECT COUNT(*) FROM call_company").fetchone()[0] != spec["catalogue_count_before"]:
                raise SystemExit("refusing: catalogue count changed before insert")
            cc.executemany(
                "INSERT INTO call_company(doc_hash, company_id, name_today, method, sure) VALUES (?,?,?,?,?)",
                cat_rows,
            )
            if cc.execute("SELECT COUNT(*) FROM call_company").fetchone()[0] != spec["expected_catalogue_after"]:
                raise SystemExit("refusing: catalogue count after insert mismatch")
            cc.commit()
        except Exception:
            try:
                cc.rollback()
            except Exception:
                pass
            raise

    # Step 2: Calls store in ONE BEGIN IMMEDIATE transaction (bases read INSIDE the txn!).
    bases: dict[str, int] = {}
    new_ids: list[int] = []
    with closing(sqlite3.connect(f"file:{target}?mode=rw", uri=True)) as conn:
        conn.execute("PRAGMA busy_timeout=60000")
        attached = False
        try:
            conn.execute("ATTACH DATABASE ? AS src", (f"file:{source}?mode=ro",))
            attached = True
            conn.execute("BEGIN IMMEDIATE")
            # Re-verify counts and doc_hash clashes inside the write lock.
            if conn.execute(f"SELECT COUNT(*) FROM main.documents WHERE doc_hash IN ({ph})", doc_hashes).fetchone()[0]:
                raise SystemExit("refusing: doc_hash clash in main.documents inside txn")
            if conn.execute(f"SELECT COUNT(*) FROM main.filings WHERE doc_hash IN ({ph})", doc_hashes).fetchone()[0]:
                raise SystemExit("refusing: doc_hash clash in main.filings inside txn")
            if conn.execute("SELECT COALESCE(MAX(doc_id),0) FROM main.documents").fetchone()[0] != spec["target_max_doc_id"]:
                raise SystemExit("refusing: target max doc_id changed inside txn")
            for t, col in ID_COLS:
                bases[t] = conn.execute(f"SELECT COALESCE(MAX({col}),0) FROM main.{t}").fetchone()[0]

            # Flush undo list BEFORE committing calls.sqlite.
            src_docs = conn.execute("SELECT doc_id,doc_hash FROM src.documents ORDER BY doc_id").fetchall()
            new_ids = [bases["documents"] + r[0] for r in src_docs]
            undo_data = dict(undo_pre)
            undo_data.update({
                "phase": "before_calls_commit",
                "bases": bases,
                "doc_ids": new_ids,
                "doc_hash_to_doc_id": {h: bases["documents"] + d for d, h in src_docs},
            })
            write_json_fsync(undo_file, undo_data)

            # documents
            cols = [r[1] for r in conn.execute("PRAGMA main.table_info(documents)")]
            sel = [f"? + {c}" if c == "doc_id" else c for c in cols]
            conn.execute(
                f"INSERT INTO main.documents({','.join(cols)}) SELECT {','.join(sel)} FROM src.documents ORDER BY doc_id",
                (bases["documents"],),
            )
            # call_date_candidates
            cols = [r[1] for r in conn.execute("PRAGMA main.table_info(call_date_candidates)")]
            sel = [f"? + {c}" if c == "candidate_id" else (f"? + {c}" if c == "doc_id" else c) for c in cols]
            conn.execute(
                f"INSERT INTO main.call_date_candidates({','.join(cols)}) SELECT {','.join(sel)} "
                "FROM src.call_date_candidates ORDER BY candidate_id",
                (bases["call_date_candidates"], bases["documents"]),
            )
            # turns + turns_fts
            cols = [r[1] for r in conn.execute("PRAGMA main.table_info(turns)")]
            sel = [f"? + {c}" if c == "turn_id" else (f"? + {c}" if c == "doc_id" else c) for c in cols]
            conn.execute(
                f"INSERT INTO main.turns({','.join(cols)}) SELECT {','.join(sel)} FROM src.turns ORDER BY turn_id",
                (bases["turns"], bases["documents"]),
            )
            conn.execute(
                "INSERT INTO main.turns_fts(rowid, text, speaker) "
                "SELECT ? + turn_id, text, speaker FROM src.turns ORDER BY turn_id",
                (bases["turns"],),
            )
            # statements + statements_fts
            cols = [r[1] for r in conn.execute("PRAGMA main.table_info(statements)")]
            sel = [f"? + {c}" if c == "stmt_id" else (f"? + {c}" if c == "doc_id" else c) for c in cols]
            conn.execute(
                f"INSERT INTO main.statements({','.join(cols)}) SELECT {','.join(sel)} FROM src.statements ORDER BY stmt_id",
                (bases["statements"], bases["documents"]),
            )
            conn.execute(
                "INSERT INTO main.statements_fts(rowid, sentence) "
                "SELECT ? + s.stmt_id, substr(t.text, s.offset_start + 1, s.offset_end - s.offset_start) "
                "FROM src.statements s JOIN src.turns t ON t.doc_id=s.doc_id AND t.turn_no=s.turn_no "
                "WHERE s.offset_end > s.offset_start ORDER BY s.stmt_id",
                (bases["statements"],),
            )
            # leftovers + leftovers_fts
            cols = [r[1] for r in conn.execute("PRAGMA main.table_info(leftovers)")]
            sel = [f"? + {c}" if c == "leftover_id" else (f"? + {c}" if c == "doc_id" else c) for c in cols]
            conn.execute(
                f"INSERT INTO main.leftovers({','.join(cols)}) SELECT {','.join(sel)} FROM src.leftovers ORDER BY leftover_id",
                (bases["leftovers"], bases["documents"]),
            )
            conn.execute(
                "INSERT INTO main.leftovers_fts(rowid, text) "
                "SELECT ? + leftover_id, text FROM src.leftovers "
                "WHERE text IS NOT NULL AND text != '' ORDER BY leftover_id",
                (bases["leftovers"],),
            )
            # filings
            cols = [r[1] for r in conn.execute("PRAGMA main.table_info(filings)")]
            conn.execute(f"INSERT INTO main.filings({','.join(cols)}) SELECT {','.join(cols)} FROM src.filings")
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"ERROR: calls.sqlite rolled back; catalogue rows remain harmless and can be undone with --undo {undo_file}")
            raise
        finally:
            if attached:
                try:
                    conn.execute("DETACH DATABASE src")
                except Exception:
                    pass

    undo_data["phase"] = "committed"
    write_json_fsync(undo_file, undo_data)

    after = db_counts(target)
    lo_after = live_only_counts(target)
    cat_after = catalogue_count(catalogue)
    if after != spec["expected_after"]:
        raise SystemExit(f"after counts differ from plan; undo with --undo {undo_file}")
    if lo_after != spec["expected_live_only_after"]:
        raise SystemExit(f"after live-only counts differ; undo with --undo {undo_file}")
    if cat_after != spec["expected_catalogue_after"]:
        raise SystemExit(f"after catalogue count {cat_after} != {spec['expected_catalogue_after']}")

    with closing(sqlite3.connect(f"file:{target}?mode=rw", uri=True)) as conn:
        qc = conn.execute("PRAGMA quick_check").fetchone()[0]
        if qc != "ok":
            raise SystemExit(f"after quick_check = {qc}; undo with --undo {undo_file}")
        fts_integrity(conn)
        hits = {}
        def first_tok(s):
            m = re.search(r"[A-Za-z0-9]{4,}", s or "")
            return m.group(0) if m else ""
        turn_row = conn.execute("SELECT rowid,text FROM turns WHERE turn_id=?", (bases["turns"] + 1,)).fetchone()
        left_row = conn.execute("SELECT rowid,text FROM leftovers WHERE leftover_id=?", (bases["leftovers"] + 1,)).fetchone()
        stmt_row = conn.execute(
            "SELECT s.stmt_id, substr(t.text, s.offset_start + 1, s.offset_end - s.offset_start) "
            "FROM statements s JOIN turns t ON t.doc_id=s.doc_id AND t.turn_no=s.turn_no WHERE s.stmt_id=?",
            (bases["statements"] + 1,),
        ).fetchone()
        for table, row in (("turns_fts", turn_row), ("leftovers_fts", left_row), ("statements_fts", stmt_row)):
            tok = first_tok(row[1]) if row else ""
            hit = conn.execute(
                f"SELECT rowid FROM {table} WHERE {table} MATCH ? AND rowid = ? LIMIT 1",
                (f'"{tok}"', row[0]),
            ).fetchone() if tok else None
            hits[table] = bool(hit)
        if not all(hits.values()):
            raise SystemExit(f"after FTS sample search failed {hits}; undo with --undo {undo_file}")

    res = {
        "applied_at": datetime.now().isoformat(timespec="seconds"),
        "target": str(target),
        "catalogue": str(catalogue),
        "source": str(source),
        "plan_file": str(plan_file),
        "undo_file": str(undo_file),
        "bases": bases,
        "doc_ids_added": len(new_ids),
        "counts_after": after,
        "live_only_after": lo_after,
        "catalogue_after": cat_after,
        "catalogue_summary": spec["catalogue_summary"],
        "fts_sample_hits": hits,
        "quick_check": qc,
        "fts_integrity_check": "ok",
    }
    write_json_fsync(result_file, res)
    print(json.dumps(res, ensure_ascii=False, indent=1))


def undo(target: Path, catalogue: Path, undo_file: Path, out_dir: Path) -> None:
    if not undo_file.exists():
        raise SystemExit(f"refusing: missing undo file {undo_file}")
    if not target.exists() or not catalogue.exists():
        raise SystemExit("refusing: target or catalogue missing")
    data = json.loads(undo_file.read_text(encoding="utf-8"))
    doc_hashes = data.get("doc_hashes") or []
    if not doc_hashes or len(set(doc_hashes)) != len(doc_hashes):
        raise SystemExit("refusing: empty or duplicate doc_hashes in undo file")
    ph = ",".join("?" * len(doc_hashes))

    # Undo calls.sqlite by doc_hash first (if any are present).
    removed_docs = 0
    with closing(sqlite3.connect(f"file:{target}?mode=rw", uri=True)) as conn:
        conn.execute("PRAGMA busy_timeout=60000")
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(f"SELECT doc_id, doc_hash FROM documents WHERE doc_hash IN ({ph})", doc_hashes).fetchall()
            ids = [r[0] for r in rows]
            if ids:
                iph = ",".join("?" * len(ids))
                tabs = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "furniture_cuts" in tabs and conn.execute(f"SELECT COUNT(*) FROM furniture_cuts WHERE doc_id IN ({iph})", ids).fetchone()[0]:
                    raise SystemExit("refusing: furniture_cuts has rows for these doc_hashes")
                if "applied_plans" in tabs and conn.execute(f"SELECT COUNT(*) FROM applied_plans WHERE doc_id IN ({iph})", ids).fetchone()[0]:
                    raise SystemExit("refusing: applied_plans has rows for these doc_hashes")
                turns = conn.execute(f"SELECT turn_id,text,speaker FROM turns WHERE doc_id IN ({iph})", ids).fetchall()
                stmts = conn.execute(
                    "SELECT s.stmt_id, substr(t.text, s.offset_start + 1, s.offset_end - s.offset_start) "
                    f"FROM statements s JOIN turns t ON t.doc_id=s.doc_id AND t.turn_no=s.turn_no WHERE s.doc_id IN ({iph})",
                    ids,
                ).fetchall()
                lefts = conn.execute(
                    f"SELECT leftover_id,text FROM leftovers WHERE doc_id IN ({iph}) AND text IS NOT NULL AND text != ''",
                    ids,
                ).fetchall()
                conn.executemany("INSERT INTO turns_fts(turns_fts, rowid, text, speaker) VALUES('delete', ?, ?, ?)", turns)
                conn.executemany("INSERT INTO statements_fts(statements_fts, rowid, sentence) VALUES('delete', ?, ?)", stmts)
                conn.executemany("INSERT INTO leftovers_fts(leftovers_fts, rowid, text) VALUES('delete', ?, ?)", lefts)
                conn.execute(f"DELETE FROM filings WHERE doc_hash IN ({ph})", doc_hashes)
                conn.execute(f"DELETE FROM turns WHERE doc_id IN ({iph})", ids)
                conn.execute(f"DELETE FROM statements WHERE doc_id IN ({iph})", ids)
                conn.execute(f"DELETE FROM leftovers WHERE doc_id IN ({iph})", ids)
                conn.execute(f"DELETE FROM call_date_candidates WHERE doc_id IN ({iph})", ids)
                conn.execute(f"DELETE FROM documents WHERE doc_id IN ({iph})", ids)
                removed_docs = len(ids)
            else:
                conn.execute(f"DELETE FROM filings WHERE doc_hash IN ({ph})", doc_hashes)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise

    # Undo companies.sqlite by doc_hash.
    with closing(sqlite3.connect(f"file:{catalogue}?mode=rw", uri=True)) as cc:
        cc.execute("PRAGMA busy_timeout=60000")
        try:
            cc.execute("BEGIN IMMEDIATE")
            cur = cc.execute(f"DELETE FROM call_company WHERE doc_hash IN ({ph})", doc_hashes)
            removed_cat = cur.rowcount
            cc.commit()
        except Exception:
            try:
                cc.rollback()
            except Exception:
                pass
            raise

    after = db_counts(target)
    lo_after = live_only_counts(target)
    cat_after = catalogue_count(catalogue)
    if "expected_before" in data and after != data["expected_before"]:
        raise SystemExit(f"undo counts differ from pre-apply:\n got {after}\n expected {data['expected_before']}")
    if "expected_live_only_before" in data and lo_after != data["expected_live_only_before"]:
        raise SystemExit("undo live-only counts differ from pre-apply")
    if "expected_catalogue_before" in data and cat_after != data["expected_catalogue_before"]:
        raise SystemExit(f"undo catalogue count {cat_after} != {data['expected_catalogue_before']}")

    with closing(sqlite3.connect(f"file:{target}?mode=rw", uri=True)) as conn:
        qc = conn.execute("PRAGMA quick_check").fetchone()[0]
        if qc != "ok":
            raise SystemExit(f"undo quick_check = {qc}")
        fts_integrity(conn)

    res = {
        "undone_at": datetime.now().isoformat(timespec="seconds"),
        "target": str(target),
        "catalogue": str(catalogue),
        "doc_hashes_removed_calls": removed_docs,
        "doc_hashes_removed_catalogue": removed_cat,
        "counts_after": after,
        "live_only_after": lo_after,
        "catalogue_after": cat_after,
        "quick_check": qc,
        "fts_integrity_check": "ok",
    }
    write_json_fsync(out_dir / "undo_result.json", res)
    print(json.dumps(res, ensure_ascii=False, indent=1))


def restore(target: Path, backup: Path) -> None:
    if not backup.exists():
        raise SystemExit(f"refusing: backup missing {backup}")
    side = backup.with_suffix(backup.suffix + ".sha256")
    if not side.exists():
        raise SystemExit(f"refusing: missing .sha256 sidecar {side}")
    want = side.read_text(encoding="utf-8").strip().split()[0]
    if not want:
        raise SystemExit(f"refusing: empty .sha256 sidecar {side}")
    got = sha256_file(backup)
    if got != want:
        raise SystemExit(f"refusing: backup hash mismatch: {got} != recorded {want}")
    if not target.exists():
        raise SystemExit(f"refusing: target missing {target}")
    safety = target.with_name(target.name + ".before_restore_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    shutil.copy2(target, safety)
    shutil.copy2(backup, target)
    if sha256_file(target) != got:
        raise SystemExit(f"restore verification failed; safety copy at {safety}")
    print(json.dumps({"restored": str(target), "from_backup": str(backup), "sha256": got,
                      "safety_copy": str(safety)}, ensure_ascii=False, indent=1))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--target", required=True)
    ap.add_argument("--catalogue", default=None)
    ap.add_argument("--source", default=None)
    ap.add_argument("--identity", default=None)
    ap.add_argument("--plan-file", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default=None)
    ap.add_argument("--restore", default=None)
    a = ap.parse_args(argv)

    target = Path(a.target)
    if a.restore:
        restore(target, Path(a.restore))
        return
    if not a.catalogue:
        raise SystemExit("refusing: --catalogue required")
    catalogue = Path(a.catalogue)
    if a.undo:
        uf = Path(a.undo)
        out_dir = Path(a.out_dir) if a.out_dir else uf.parent
        undo(target, catalogue, uf, out_dir)
        return
    if not a.source or not a.plan_file:
        raise SystemExit("refusing: --source and --plan-file required")
    source = Path(a.source)
    plan_file = Path(a.plan_file)
    out_dir = Path(a.out_dir) if a.out_dir else plan_file.parent
    if a.plan:
        if not a.identity:
            raise SystemExit("refusing: --identity required for --plan")
        spec = make_plan(target, catalogue, source, Path(a.identity), plan_file)
        print(json.dumps({
            "planned": str(plan_file),
            "source_docs": spec["expected_new_doc_ids_count"],
            "expected_new_doc_id_first": spec["expected_new_doc_id_first"],
            "expected_new_doc_id_last": spec["expected_new_doc_id_last"],
            "catalogue_summary": spec["catalogue_summary"],
        }, ensure_ascii=False, indent=1))
        return
    spec = check_preconditions(target, catalogue, source, plan_file)
    if a.check and not a.apply:
        print(json.dumps({
            "preflight": "ok",
            "target": str(target),
            "catalogue": str(catalogue),
            "source": str(source),
            "source_docs": spec["expected_new_doc_ids_count"],
            "catalogue_before": spec["catalogue_count_before"],
            "catalogue_after": spec["expected_catalogue_after"],
            "catalogue_summary": spec["catalogue_summary"],
        }, ensure_ascii=False, indent=1))
        return
    if not a.apply:
        raise SystemExit("nothing done: use --plan, --check, --apply, --undo <file>, or --restore <backup>")
    apply_merge(target, catalogue, source, plan_file, out_dir, spec)


if __name__ == "__main__":
    main()
