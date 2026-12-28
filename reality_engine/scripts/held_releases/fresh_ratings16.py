"""Fresh ratings sample evaluation (28 Dec 2026).

Evaluates strictly fresh companies already read by MSI's text_reader
(D:\\Eastern\\ratings\\text_reader\\run\\rows.jsonl) through the exact same
ratings_store2 -> witness -> ratings_ask2 gate used by check_ratings16.py.

Fixed seeded rule (written before reading row outcomes):
- Universe: every BSE scrip with >= 1 ok doc in rows.jsonl (not in comb_nids),
  zero docs in ratings_combined.sqlite (scrip not in comb_scrips),
  no newsid/scrip/isin/company_name (lowercased) or key(company_name) in ban/denied
  built from proof4*.json, prior.json and truth5127.json, and passing dated.json
  eligible() as in truth.py.
- Order: sorted(universe) shuffled with random.Random(20261228).
- Draw: ALL companies in the shuffled universe (no arbitrary cutoff, no hand-picking).
- INC rule: any move from 'ISSUER NOT COOPERATING' is reported separately and never
  counted as an upgrade toward the 40-line bar.

Reads local copies in .tmp/ratings_part1/ only; never mutates MSI or served stores.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
import random
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

SEED = 20261228
EXPECTED_SHA = {
    "truth5127.json": "7110af251a2ac7b6ae63f8bd01941a0a4dd939707c652679a5356e6fb8d00d14",
    "ratings_ask2.py": "14aa8cace4671794afa41ce217066c52c6053a76a9b1f233934ea65a5f17cee0",
}
INC_RE = re.compile(r"(?i)issuer\s+not\s+co-?operating|\bINC\b")


def key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\b(limited|ltd)\b", "", (s or "").lower()))


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def is_inc_move(row: dict) -> bool:
    return bool(INC_RE.search(row.get("from_grade") or ""))


def load_ban(work: Path) -> tuple[set[str], set[str]]:
    ban: set[str] = set()

    def add(o) -> None:
        if isinstance(o, dict):
            for v in o.values():
                add(v)
        elif isinstance(o, list):
            for v in o:
                add(v)
        else:
            ban.add(str(o).strip().lower())

    for f in [*sorted(work.glob("proof4*.json")), work / "prior.json", work / "truth5127.json"]:
        add(json.loads(f.read_text(encoding="utf-8")))
    denied = {key(s) for s in ban if len(s) < 120}
    return ban, denied


def load_modules(work: Path):
    import types

    sys.dont_write_bytecode = True
    s = str(work.resolve())
    if s not in sys.path:
        sys.path.insert(0, s)
    import join7 as j7
    # Load ratings_store from the local copy without requiring MSI's D:\Eastern\ratings\join* tree.
    rs_src = (work / "ratings_store.py").read_text(encoding="utf-8")
    rs_src = rs_src.replace(
        "JOIN_IMPL, JOIN_MODULE_PATH = select_join_module()",
        f"JOIN_IMPL, JOIN_MODULE_PATH = 'join7', Path({str((work / 'join7.py').resolve())!r})",
    )
    rs = types.ModuleType("ratings_store")
    rs.__file__ = str((work / "ratings_store.py").resolve())
    sys.modules["ratings_store"] = rs
    exec(compile(rs_src, rs.__file__, "exec"), rs.__dict__)
    # Load tr.py without reading MSI's prompt_round2.txt (rules.py only uses string helpers).
    tr_src = (work / "tr.py").read_text(encoding="utf-8").replace(
        'PROMPT = (RATINGS / "round2" / "prompt_round2.txt").read_text(encoding="utf-8")',
        'PROMPT = ""',
    )
    tr_mod = types.ModuleType("tr")
    tr_mod.__file__ = str((work / "tr.py").resolve())
    sys.modules["tr"] = tr_mod
    exec(compile(tr_src, tr_mod.__file__, "exec"), tr_mod.__dict__)
    import ratings_store2 as rs2
    import ratings_ask2 as ask

    return j7, rs, rs2, ask


def build_stage(work: Path) -> dict:
    for name, digest in EXPECTED_SHA.items():
        actual = sha256(work / name)
        if actual != digest:
            raise SystemExit(f"HOLD: unexpected SHA-256 for {name}: {actual}")

    static = json.loads((work / "static_tables.json").read_text(encoding="utf-8"))
    comb_scrips = set(static["comb_scrips"])
    comb_nids = set(static["comb_nids"])
    cat_cols = static["cat_cols"]
    cat_by_nid = {r[0]: dict(zip(cat_cols, r)) for r in static["cat_rows"]}
    comp_cols = static["comp_cols"]
    comp_by_scrip = {r[0]: dict(zip(comp_cols, r)) for r in static["comp_rows"]}

    ban, denied = load_ban(work)
    dated = json.loads((work / "dated.json").read_text(encoding="utf-8"))

    def eligible(scrip: str) -> bool:
        return not any(
            key(a) in denied
            for a, _l, _h in dated.get(scrip, [])
            if len(key(a)) > 6 and re.search(r"\b(limited|ltd)\b", a, re.I)
        )

    # First pass: collect eligible strictly fresh company IDs from metadata only.
    recs_by_nid: dict[str, dict] = {}
    fresh_by_scrip: dict[str, list[str]] = defaultdict(list)
    for line in (work / "rows.jsonl").open(encoding="utf-8"):
        if not line.endswith("\n"):
            continue
        rec = json.loads(line)
        nid = rec["newsid"]
        if nid in comb_nids or nid not in cat_by_nid:
            continue
        c = cat_by_nid[nid]
        scrip = c["scrip"]
        if scrip in comb_scrips:
            continue
        if any(c.get(k) and str(c[k]).lower() in ban for k in ("newsid", "scrip", "isin", "company_name")):
            continue
        if key(c.get("company_name", "")) in denied:
            continue
        if not eligible(scrip):
            continue
        recs_by_nid[nid] = rec
        fresh_by_scrip[scrip].append(nid)

    drawn_scrips = sorted(fresh_by_scrip)
    random.Random(SEED).shuffle(drawn_scrips)

    j7, rs, rs2, ask = load_modules(work)
    text_code = sha256(work / "rules.py")

    db_path = work / "fresh_ratings.sqlite"
    if db_path.exists():
        db_path.unlink()
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    for stmt in rs.SCHEMA_STATEMENTS:
        if "events" in stmt and "CREATE TABLE" in stmt:
            stmt = stmt.replace(
                "input_row_hash TEXT,",
                "input_row_hash TEXT, reader TEXT, action_words TEXT, "
                "sure_reader INTEGER, withheld TEXT, conflict TEXT, served INTEGER, inst_kind TEXT,",
            )
        if "documents" in stmt and "CREATE TABLE" in stmt:
            stmt = stmt.replace("newsid TEXT PRIMARY KEY, scrip", "newsid TEXT, scrip").replace(
                "doc_hash TEXT)", "doc_hash TEXT, reader TEXT, PRIMARY KEY (newsid, reader))"
            )
        con.execute(stmt)
    con.execute("CREATE INDEX IF NOT EXISTS idx_events_doc ON events(newsid)")  # ssd-ok: one-off in-memory or scratch audit copy, small

    for tbl, cols_k, rows_k in (
        ("catalogue_docs", "cat_cols", "cat_rows"),
        ("companies", "comp_cols", "comp_rows"),
        ("company_sector", "sector_cols", "sector_rows"),
    ):
        cols = static[cols_k]
        if static[rows_k]:
            con.executemany(
                f"INSERT OR REPLACE INTO {tbl}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                static[rows_k],
            )

    doc_cols = list(rs.DOC_FIELDS) + ["doc_hash", "reader"]
    ev_cols = list(rs2.COLS)
    n_docs = 0
    n_events = 0
    for scrip in drawn_scrips:
        for nid in sorted(fresh_by_scrip[scrip]):
            rec = recs_by_nid[nid]
            c = cat_by_nid[nid]
            doc = {k: c.get(k, "") for k in ("scrip", "symbol", "company_name", "isin", "filing_date", "filing_time_ist")}
            doc.update(
                newsid=nid,
                pages=rec.get("pages"),
                model_rows=len(rec["rows"]),
                reader_model=rec.get("model"),
                completed_at=rec.get("read_at"),
                join_status="ok",
                join_code_sha256=text_code,
                join_impl="text",
                reader="text",
            )
            con.execute(
                f"INSERT OR REPLACE INTO documents({','.join(doc_cols)}) VALUES ({','.join('?' * len(doc_cols))})",
                tuple(doc.get(col) for col in doc_cols),
            )
            events = rs2.text_events(rec, cat_by_nid, comp_by_scrip, j7, text_code)
            for e in events:
                e = dict(e)
                e["reader"] = "text"
                e.setdefault("action_words", "")
                e.update(
                    sure_reader=e["sure"],
                    withheld="",
                    conflict="",
                    served=1,
                    inst_kind=rs2.inst_kind(e["instrument"] or "", e["rating_full"] or ""),
                )
                con.execute(
                    f"INSERT OR REPLACE INTO events({','.join(ev_cols)}) VALUES ({','.join('?' * len(ev_cols))})",
                    tuple(e.get(col) for col in ev_cols),
                )
                n_events += 1
            n_docs += 1
    con.commit()

    # Exact witness.py wanted() logic to find PDFs needed for witness gating.
    by_issuer: dict[str, list[dict]] = defaultdict(list)
    for r in con.execute("SELECT * FROM events WHERE served=1 ORDER BY filing_time_ist, newsid, event_id"):
        if ask.own_issuer(r):
            by_issuer[r["filer_isin"] or r["filer_scrip"]].append(ask._event(r))
    need: set[str] = set()
    for evs in by_issuer.values():
        for e in evs:
            if ask.stated_change(e):
                need.add(e["newsid"])
        for p in ask.rating_changes(evs):
            need |= {p["old"]["newsid"], p["new"]["newsid"]}
    con.close()

    # Write drawn company list and needed PDFs.
    draw_meta = {
        "seed": SEED,
        "rule": "all strictly fresh eligible companies in text_reader/run/rows.jsonl (zero docs in ratings_combined.sqlite, outside proof4*.json, prior.json, truth5127.json, dated.json eligible), shuffled with random.Random(20261228)",
        "drawn_companies": len(drawn_scrips),
        "drawn_docs": n_docs,
        "events_inserted": n_events,
        "need_pdfs": sorted(need),
        "scrips": [
            {"scrip": s, "company_name": comp_by_scrip.get(s, {}).get("company_name", ""), "newsids": sorted(fresh_by_scrip[s])}
            for s in drawn_scrips
        ],
    }
    (work / "draw_meta.json").write_text(json.dumps(draw_meta, indent=2), encoding="utf-8")
    (work / "need_pdfs.txt").write_text("".join(f"{n}.pdf\n" for n in sorted(need)), encoding="utf-8")
    summary = {k: draw_meta[k] for k in ("seed", "drawn_companies", "drawn_docs", "events_inserted")}
    summary["need_pdfs"] = len(need)
    print(json.dumps(summary))
    return summary


def witness_stage(work: Path) -> dict:
    import pymupdf

    need = [l.strip().removesuffix(".pdf") for l in (work / "need_pdfs.txt").read_text(encoding="utf-8").splitlines() if l.strip()]
    out_db = work / "witness.sqlite"
    con = sqlite3.connect(str(out_db))
    con.execute("CREATE TABLE IF NOT EXISTS page(newsid text, page int, text text, primary key(newsid, page))")
    have = {r[0] for r in con.execute("SELECT DISTINCT newsid FROM page")}
    fetch = sorted(set(need) - have)
    cache = work / "pdf_cache"
    cache.mkdir(exist_ok=True)
    if fetch:
        list_file = cache / "fetch.txt"
        list_file.write_text("".join(f"{n}.pdf\n" for n in fetch), encoding="utf-8")
        rclone = shutil.which("rclone")
        if not rclone:
            raise SystemExit("rclone not found")
        subprocess.run(
            [
                rclone,
                "copy",
                "gdrive:InfoDiffusion_archive/credit_ratings",
                str(cache),
                "--files-from",
                str(list_file),
                "--no-traverse",
                "--transfers",
                "8",
                "-q",
            ],
            check=False,
            stdin=subprocess.DEVNULL,
        )
        list_file.unlink()
    missing = 0
    extracted = 0
    for n in fetch:
        f = cache / f"{n}.pdf"
        if not f.exists():
            missing += 1
            continue
        try:
            with pymupdf.open(f) as doc:
                con.executemany(
                    "INSERT OR REPLACE INTO page VALUES(?,?,?)",
                    [(n, i + 1, p.get_text("text", sort=True)) for i, p in enumerate(doc)],
                )
            extracted += 1
        except Exception:
            missing += 1
    con.commit()
    with_text = con.execute(
        "SELECT COUNT(*) FROM (SELECT newsid FROM page GROUP BY newsid HAVING SUM(LENGTH(text)) > 200)"
    ).fetchone()[0]
    total_docs = con.execute("SELECT COUNT(DISTINCT newsid) FROM page").fetchone()[0]
    con.close()
    res = {"need": len(need), "fetched": len(fetch), "extracted": extracted, "missing": missing, "docs_with_text": with_text, "total_docs": total_docs}
    print(json.dumps(res))
    return res


def audit_stage(work: Path, out_json: Path | None = None) -> dict:
    _, _, _, ask = load_modules(work)
    db_path = work / "fresh_ratings.sqlite"
    witness_path = work / "witness.sqlite"
    ask.DEFAULT_DB = db_path
    ask.WITNESS_DB = witness_path
    ask._PAGES.clear()

    draw = json.loads((work / "draw_meta.json").read_text(encoding="utf-8"))
    stats = Counter()
    companies_report = []
    counted_lines = []
    inc_lines = []
    rejections = []

    with closing(ask._open(db_path)) as db:
        for item in draw["scrips"]:
            code = item["scrip"]
            eligible_nids = set(item["newsids"])
            own, _other = ask.company_events_split(db, dict(scrip=code))
            own = [e for e in own if e["newsid"] in eligible_nids]
            sure = [e for e in own if e["sure"] == 1 and e["is_root"] == 1]
            accepted, rejected = ask.judge(own)
            ans = ask.ask_changes(code, db_path=db_path)

            c_counted = []
            c_inc = []
            for row in ans.get("changes", []):
                sources = {s["source_id"] for s in row["sources"]}
                if not sources or not sources <= eligible_nids:
                    stats["outside_pool"] += 1
                    continue
                rec = dict(code=code, company_name=item["company_name"], **row)
                if is_inc_move(rec):
                    c_inc.append(rec)
                    inc_lines.append(rec)
                else:
                    c_counted.append(rec)
                    counted_lines.append(rec)

            c_rej = [{k: r[k] for k in ("source_id", "page", "status", "reason", "from_grade", "to_grade", "claimed")} for r in rejected]
            rejections.extend([dict(code=code, **r) for r in c_rej])

            stats["companies"] += 1
            stats["filings"] += len(eligible_nids)
            stats["own_rows"] += len(own)
            stats["sure_roots"] += len(sure)
            stats["before_witness"] += len(accepted) + len(rejected)
            stats["before_grouping"] += len(accepted)
            stats["reclassified"] += len(ans.get("reclassified_not_a_change", []))
            stats["doubtful"] += len(ans.get("doubtful", []))
            stats["printed_only"] += ans.get("printed_only_lines", 0)

            companies_report.append(
                {
                    "code": code,
                    "company_name": item["company_name"],
                    "docs": len(eligible_nids),
                    "own_rows": len(own),
                    "sure_roots": len(sure),
                    "before_witness": len(accepted) + len(rejected),
                    "before_grouping": len(accepted),
                    "counted_non_inc": len(c_counted),
                    "inc_migrations": len(c_inc),
                    "rejected": len(c_rej),
                    "reclassified": len(ans.get("reclassified_not_a_change", [])),
                    "doubtful": len(ans.get("doubtful", [])),
                    "printed_only": ans.get("printed_only_lines", 0),
                }
            )

    stats["counted_non_inc_lines"] = len(counted_lines)
    stats["counted_non_inc_issuers"] = len({r["code"] for r in counted_lines})
    stats["counted_non_inc_filings"] = len({s["source_id"] for r in counted_lines for s in r["sources"]})
    stats["inc_migration_lines"] = len(inc_lines)
    stats["inc_migration_issuers"] = len({r["code"] for r in inc_lines})

    report = {
        "seed": draw["seed"],
        "rule": draw["rule"],
        "counts": dict(stats),
        "counted_non_inc_lines": counted_lines,
        "inc_migration_lines": inc_lines,
        "rejected": rejections,
        "companies": companies_report,
    }
    target = out_json or (work / "fresh_ratings16_report.json")
    target.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(dict(stats), indent=2, sort_keys=True))
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", default=".tmp/ratings_part1")
    ap.add_argument("--stage", choices=("build", "witness", "audit", "all"), required=True)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    work = Path(args.work)
    if args.stage in ("build", "all"):
        build_stage(work)
    if args.stage in ("witness", "all"):
        witness_stage(work)
    if args.stage in ("audit", "all"):
        audit_stage(work, Path(args.out) if args.out else None)


if __name__ == "__main__":
    main()
