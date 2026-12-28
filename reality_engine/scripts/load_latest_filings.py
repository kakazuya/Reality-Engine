"""Load staged call transcripts and investor presentations into search.

    python -I -B reality_engine/scripts/load_latest_filings.py load STAGING.db --db STORE.db [--apply]
    python -I -B reality_engine/scripts/load_latest_filings.py check --db STORE.db --ann bse_announcements.db

`load` is a dry run without --apply. Only staging rows with status 'ok' are
loaded, one document per PDF, into corporate_documents, raw_documents,
document_chunks and intelligence_fts. Re-running adds nothing.
`check` exits 1 when the newest searchable filing of either kind is more than
--max-lag days older than the newest one BSE has announced.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from reality_engine.db.readonly import connect_ro  # noqa: E402

KINDS = {"Investor Presentation": "INVESTOR_PRESENTATION",
         "Earnings Call Transcript": "CONCALL_TRANSCRIPT"}
URL = "https://www.bseindia.com/xml-data/corpfiling/AttachHis/"
CHUNK = 2000
BATCH = 100  # documents per transaction: other writers wait only 5 s
SINCE = "2026-10-01"  # same floor as the hand load of 28 December
SETTLED = frozenset({"ok", "notice only", "needs OCR", "garbled", "scan: needs OCR"})
CANDIDATES = (
    "select ATTACHMENTNAME, SCRIP_CD, symbol, substr(DT_TM, 1, 10), SUBCATNAME from ann"
    " where DT_TM>=? and ATTACHMENTNAME<>''"
    " and (SUBCATNAME in ('Investor Presentation', 'Earnings Call Transcript')"
    " or (coalesce(SUBCATNAME, '')<>'AGM' and (coalesce(HEADLINE, '') like '%transcript%'"
    " or coalesce(NEWSSUB, '') like '%transcript%')))"
    " order by DT_TM desc, ATTACHMENTNAME, SCRIP_CD"
)
# Same split of CANDIDATES rows as fetch_new's kind rule (Investor Presentation wins,
# everything else matching the transcript/selection rule is an Earnings Call Transcript).
KIND_SQL = {
    "Investor Presentation": "ATTACHMENTNAME<>'' and SUBCATNAME='Investor Presentation'",
    "Earnings Call Transcript": (
        "ATTACHMENTNAME<>'' and coalesce(SUBCATNAME, '')<>'Investor Presentation' and ("
        "SUBCATNAME='Earnings Call Transcript' or (coalesce(SUBCATNAME, '')<>'AGM' and ("
        "coalesce(HEADLINE, '') like '%transcript%' or coalesce(NEWSSUB, '') like '%transcript%')))"
    ),
}


def split(text: str, size: int = CHUNK) -> list[str]:
    """Cut a page into pieces of at most `size` characters, on line ends when possible."""
    out, text = [], text.strip()
    while len(text) > size:
        cut = text.rfind("\n", size // 2, size)
        if cut < 0:
            cut = text.rfind(" ", size // 2, size)
        cut = cut if cut > 0 else size
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    return out + [text] if text else out


def file_name(url: str) -> str:
    return url.rsplit("/", 1)[-1].rsplit("Pname=", 1)[-1].lower()


def searchable_files(con: sqlite3.Connection) -> set[str]:
    """PDF names that have searchable text, whichever URL form stored them."""
    return {file_name(url) for (url,) in con.execute(
        "select r.source_url from raw_documents r where r.source_url like '%bseindia%'"
        " and exists(select 1 from document_chunks c where c.doc_id=r.doc_id)")}


def init_staging(con: sqlite3.Connection) -> None:
    """Staging tables shared with the hand load (filing, page, filing_company)."""
    con.executescript("""
        create table if not exists filing(name text primary key, symbol text, filed text, kind text,
            status text, pages int, chars int);
        create table if not exists page(name text, page int, text text, primary key(name, page));
        create table if not exists filing_company(name text, scrip text, symbol text, filed text,
            primary key(name, scrip));
    """)


def filing_candidates(ann: Path, since: str = SINCE) -> tuple[dict[str, tuple[str, str, str]], list[tuple]]:
    """Newest-first unique attachments and every company link from the announcement store."""
    filings: dict[str, tuple[str, str, str]] = {}
    companies: dict[tuple[str, str], tuple[str, str, str, str]] = {}
    with closing(connect_ro(ann)) as feed:
        rows = feed.execute(CANDIDATES, (since,)).fetchall()
    for name, scrip, symbol, filed, subcat in rows:
        name = str(name)
        if not name or not filed:
            continue
        kind = "Investor Presentation" if subcat == "Investor Presentation" else "Earnings Call Transcript"
        if name not in filings:
            filings[name] = (symbol or "", filed, kind)
        elif kind == "Investor Presentation" and filings[name][2] != kind:
            filings[name] = (filings[name][0], filings[name][1], kind)
        companies.setdefault((name, str(scrip)), (name, str(scrip), symbol or "", filed))
    return filings, list(companies.values())


def classify(pages: list[str]) -> str:
    """Same quality flags as the hand load: ok, notice only, needs OCR or garbled."""
    n = len(pages)
    whole = " ".join(pages)
    flat = re.sub(r"\s+", " ", whole).strip()
    low = flat.lower()
    if (n <= 2 and len(flat) < 2500
            and re.search(r"http|www\.|click here|link|dial|available on (?:the )?(?:company.{0,2}s? )?website", low)) \
            or (n <= 3 and "dial" in low and "moderator" not in low):
        return "notice only"
    if sum(len(t.strip()) < 100 for t in pages) * 2 > n or len(flat) < 500:
        return "needs OCR"
    if len(re.findall(r"[\x00-\x08\x0e-\x1f]", whole)) > 50:
        return "garbled"
    return "ok"


def pdf_pages(body: bytes) -> list[str]:
    """Extract text page by page from PDF bytes in memory; PDFs are not kept."""
    import pymupdf

    with pymupdf.open(stream=body, filetype="pdf") as doc:
        return [page.get_text() for page in doc]


def fetch_new(
    staging: Path,
    store: Path,
    ann: Path,
    download,
    *,
    extract=None,
    since: str = SINCE,
    limit: int | None = None,
    seconds: float | None = None,
    deadline: float | None = None,
    clock=None,
    checkpoint=None,
    stats: dict | None = None,
) -> dict:
    """Fetch attachments not already searchable or settled in staging; commit one filing at a time.

    A rerun skips held files and every settled staging row, so a power cut only costs the
    filing that was being written. `download(name)` returns PDF bytes or None; a refusal
    (`PermissionError`) stops at once and leaves earlier filings committed. `deadline` is an
    absolute monotonic time shared with the caller's load and check stages.
    """
    clock = clock or time.monotonic
    if deadline is None and seconds is not None:
        deadline = clock() + seconds
    stats = stats if stats is not None else {}
    staging.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect_ro(store)) as reader:
        held = searchable_files(reader)
    with closing(sqlite3.connect(staging, timeout=60)) as con:
        con.execute("pragma synchronous=FULL")
        init_staging(con)
        filings, companies = filing_candidates(ann, since)
        with con:
            con.executemany("insert or ignore into filing_company values(?,?,?,?)", companies)
        settled = {name.lower() for name, status in con.execute("select name, status from filing") if status in SETTLED}
        already_held = sum(1 for name in filings if name.lower() in held)
        already_staged = sum(1 for name in filings if name.lower() not in held and name.lower() in settled)
        todo = [(name, info) for name, info in filings.items()
                if name.lower() not in held and name.lower() not in settled]
        stats.update({
            "candidates": len(filings), "already_held": already_held, "already_staged": already_staged,
            "to_fetch": len(todo), "fetched": 0, "ok": 0, "notice_only": 0, "needs_ocr": 0,
            "garbled": 0, "not_downloaded": 0, "unreadable": 0, "deferred": 0,
        })
        for index, (name, (symbol, filed, kind)) in enumerate(todo):
            if ((limit is not None and stats["fetched"] >= limit)
                    or (deadline is not None and clock() >= deadline)):
                stats["deferred"] = len(todo) - index
                break
            if checkpoint:
                checkpoint()
            body = None
            try:
                body = download(name)
            except PermissionError:
                raise
            except Exception:  # noqa: BLE001 - one bad response is retried on a later run
                body = None
            pages: list[str] = []
            if not body:
                status = "not downloaded"
            else:
                try:
                    pages = [str(text or "") for text in (extract or pdf_pages)(body)]
                    status = classify(pages)
                except Exception as exc:  # noqa: BLE001 - named in staging and retried later
                    status = f"unreadable {type(exc).__name__}"
                    pages = []
            with con:
                con.execute("delete from page where name=?", (name,))
                con.execute("insert or replace into filing values(?,?,?,?,?,?,?)",
                            (name, symbol, filed, kind, status, len(pages), sum(map(len, pages))))
                con.executemany("insert into page values(?,?,?)",
                                [(name, page, text) for page, text in enumerate(pages, 1)])
            stats["fetched"] += 1
            key = {"ok": "ok", "notice only": "notice_only", "needs OCR": "needs_ocr",
                   "garbled": "garbled", "not downloaded": "not_downloaded"}.get(status, "unreadable")
            stats[key] += 1
    return stats


class Identity:
    """Company of a BSE code on the filing day. Dated history wins over today's master row."""

    def __init__(self, con: sqlite3.Connection):
        self.master = {str(code): (isin, nse) for isin, nse, code in con.execute(
            "select isin, nse_symbol, bse_code from master_companies where bse_code is not null")}
        self.bse: dict[str, list] = {}
        self.nse: dict[str, list] = {}
        rows = con.execute("select exchange, symbol, isin, first_date, last_date from symbol_isin_history"
                           " order by first_date desc").fetchall()
        newest = max((r[4] for r in rows), default="")
        for exchange, symbol, isin, first, last in rows:
            until = "9999" if last == newest else last  # still trading when the history ends
            if exchange == "BSE":
                self.bse.setdefault(str(symbol), []).append((first, until, isin))
            elif exchange == "NSE":
                self.nse.setdefault(isin, []).append((first, until, symbol))

    def resolve(self, scrip: str, filed: str, staged: str | None) -> tuple[str, str, str] | None:
        """(ISIN on the filing day, symbol on that day, master-row ISIN)."""
        if scrip not in self.master:
            return None  # corporate_documents needs a master row; reported as unmapped
        master_isin, today = self.master[scrip]
        isin = next((i for first, last, i in self.bse.get(scrip, []) if first <= filed <= last), master_isin)
        symbol = next((s for first, last, s in self.nse.get(isin, []) if first <= filed <= last), None) or staged or today
        return (isin, symbol, master_isin) if symbol else None


def load(staging: Path, store: Path, apply: bool, *, deadline: float | None = None, clock=None) -> dict:
    """Plan every document, then write them in batches; each batch is all or nothing."""
    clock = clock or time.monotonic
    stage = connect_ro(staging)
    con = sqlite3.connect(store, timeout=60, isolation_level=None) if apply else connect_ro(store)
    who = Identity(con)
    companies: dict[str, list] = {}
    for name, scrip, symbol in stage.execute("select name, scrip, symbol from filing_company order by name, scrip"):
        companies.setdefault(name, []).append((str(scrip), symbol))
    held = searchable_files(con)
    listed = {file_name(url): url for (url,) in con.execute(
        "select source_url from corporate_documents where source_url like '%bseindia%'")}
    empty = {file_name(url): (doc_id, url) for doc_id, url in con.execute(
        "select doc_id, source_url from raw_documents where source_url like '%bseindia%'")
        if file_name(url) not in held}
    count = {"documents": 0, "chunks": 0, "already_held": 0, "listed_without_text": 0,
             "same_text_twice": 0, "unmapped": 0, "no_text": 0, "deferred_documents": 0}
    unmapped: set[str] = set()
    seen: set[tuple] = set()
    plan = []
    rows = stage.execute("select name, symbol, filed, kind from filing where status='ok' order by symbol, filed, name").fetchall()
    for name, symbol, filed, kind in rows:
        if name.lower() in held:
            count["already_held"] += 1
            continue
        found = None
        for scrip, staged in companies.get(name, []):
            found = who.resolve(scrip, filed, staged or symbol)
            if found:
                break
        if not found:
            count["unmapped"] += 1
            unmapped.update(s for s, _ in companies.get(name, []))
            continue
        isin, sym, master_isin = found
        pages = stage.execute("select page, text from page where name=? order by page", (name,)).fetchall()
        head = f"[{sym} | {kind} | filed {filed}"
        chunks = [f"{head} | p{page}]\n{piece}" for page, text in pages for piece in split(text or "")]
        if not chunks:
            count["no_text"] += 1
            continue
        digest = hashlib.sha256("\f".join(t or "" for _, t in pages).encode("utf-8", "replace")).hexdigest()
        twin = con.execute("select isin, published_date from raw_documents where sha256_hash=?", (digest,)).fetchone()
        if (digest, isin, filed) in seen or (twin and tuple(twin) == (isin, filed) and name.lower() not in empty):
            count["same_text_twice"] += 1
            continue
        same = digest
        if twin or any(d == digest for d, _, _ in seen):
            digest = hashlib.sha256((digest + name).encode()).hexdigest()  # other company or day
        seen.add((same, isin, filed))
        count["documents"] += 1
        count["chunks"] += len(chunks)
        count["listed_without_text"] += name.lower() in listed
        held.add(name.lower())
        plan.append((name, isin, master_isin, sym, filed, kind, digest, chunks))
    try:
        if apply:
            for start in range(0, len(plan), BATCH):
                if deadline is not None and clock() >= deadline:
                    count["deferred_documents"] = len(plan) - start
                    break
                write(con, plan[start:start + BATCH], listed, empty)
    finally:
        con.close()
        stage.close()
    count["unmapped_scrips"] = sorted(unmapped)
    return count


def write(con: sqlite3.Connection, plan: list, listed: dict, empty: dict) -> None:
    con.execute("pragma cache_size=-262144")
    con.execute("pragma temp_store=memory")
    con.execute("begin immediate")
    try:
        next_id = con.execute("select coalesce(max(chunk_id), 0) from document_chunks").fetchone()[0]
        chunk_rows, fts_rows = [], []
        for name, isin, master_isin, sym, filed, kind, digest, chunks in plan:
            key, doc_type = name.lower(), KINDS[kind]
            url = listed.get(key) or (empty.get(key, (None, None))[1]) or URL + name
            title = f"{sym} {kind} filed {filed}"
            if key in listed:  # keep the listed row's fields; only mark it read
                con.execute("update corporate_documents set is_processed=1,"
                            " publication_date=coalesce(publication_date, ?) where source_url=?", (filed, url))
            else:
                con.execute("insert into corporate_documents(isin, symbol, doc_type, title, doc_date, source_url,"
                            " is_processed, source, discovery_source, event_date, event_source, publication_date)"
                            " values(?,?,?,?,?,?,1,'bse_official','latest_filings',?,'doc_date',?)",
                            (master_isin, sym, doc_type, title, filed, url, filed, filed))
            if key in empty:
                doc_id = empty[key][0]
            else:
                doc_id = con.execute(
                    "insert into raw_documents(title, source_type, published_date, source_url, sha256_hash, symbol,"
                    " isin, symbol_source, event_date, event_source) values(?,?,?,?,?,?,?,'latest_filings',?,'doc_date')",
                    (title, doc_type, filed, url, digest, sym, isin, filed)).lastrowid
            for index, content in enumerate(chunks):
                next_id += 1
                chunk_rows.append((next_id, doc_id, index, content, filed, sym, isin, filed))
                fts_rows.append((next_id, sym, isin, doc_type, filed, content))
        con.executemany("insert into document_chunks(chunk_id, doc_id, chunk_index, content, published_date, symbol,"
                        " isin, event_date, event_source) values(?,?,?,?,?,?,?,?,'doc_date')", chunk_rows)
        con.executemany("insert into intelligence_fts(chunk_id, symbol, isin, source_type, document_date,"
                        " document_text) values(?,?,?,?,?,?)", fts_rows)
        con.execute("commit")
    except BaseException:
        con.execute("rollback")
        raise


def check(store: Path, ann: Path, max_lag: int, today: dt.date | None = None,
          window: int = 30, max_missing: float = 0.10, max_feed_age: int = 4) -> tuple[bool, list[str]]:
    """Stale when the feed is old, the newest text lags it, or too many recent filings have no text."""
    today = today or dt.date.today()
    with closing(connect_ro(store)) as con, closing(connect_ro(ann)) as feed:
        held = searchable_files(con)
        since = (today - dt.timedelta(days=window)).isoformat()
        ok, lines = True, []
        columns = {row[1] for row in feed.execute("pragma table_info(ann)")}
        where_sql = KIND_SQL if {"HEADLINE", "NEWSSUB"} <= columns else {
            kind: f"ATTACHMENTNAME<>'' and SUBCATNAME='{kind}'" for kind in KINDS
        }
        for kind, doc_type in KINDS.items():
            where = where_sql[kind]
            # Both queries carry DT_TM first so SQLite uses idx_ann_dt_tm; the old
            # distinct query scanned ix_att over 2 M rows and hit the 30 s timeout.
            announced = feed.execute(f"select max(DT_TM) from ann where {where}").fetchone()[0]
            announced = announced[:10] if announced else None
            newest = con.execute(
                "select max(r.published_date) from raw_documents r where r.source_type=?"
                " and exists(select 1 from document_chunks c where c.doc_id=r.doc_id)", (doc_type,)).fetchone()[0]
            recent = {n for (n,) in feed.execute(
                f"select ATTACHMENTNAME from ann where DT_TM>=? and {where}", (since,)) if n}
            missing = sum(n.lower() not in held for n in recent)
            day = lambda value: dt.date.fromisoformat(value[:10])
            good = (bool(announced and newest) and (today - day(announced)).days <= max_feed_age
                    and (day(announced) - day(newest)).days <= max_lag
                    and missing <= max_missing * len(recent))
            ok = ok and good
            lines.append(f"{'OK' if good else 'STALE'} {kind}: newest searchable {newest}, newest announced {announced},"
                         f" without text {missing} of {len(recent)} in {window} days")
        return ok, lines


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("load")
    one.add_argument("staging", type=Path)
    one.add_argument("--db", type=Path, required=True)
    one.add_argument("--apply", action="store_true")
    two = sub.add_parser("check")
    two.add_argument("--db", type=Path, required=True)
    two.add_argument("--ann", type=Path, required=True)
    two.add_argument("--max-lag", type=int, default=2)
    args = parser.parse_args()
    if args.command == "load":
        process = psutil.Process()
        before = process.io_counters().write_bytes
        print(load(args.staging, args.db, args.apply))
        print(f"written_mb {(process.io_counters().write_bytes - before) / 1e6:.0f}")
        return 0
    ok, lines = check(args.db, args.ann, args.max_lag)
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
